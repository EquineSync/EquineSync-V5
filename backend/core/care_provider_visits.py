"""Completed provider visits in the horse's care ledger (FF-08; Providers FF-46-R008).

Founder, 31 Oct 2026 (via the lead): once a provider marks a visit complete,
what the visit already shows the owner goes into the horse's care ledger
automatically. Providers authorizes the provider and the completion and calls
``record_completed_visit`` once per horse; Care keeps the entry, tagged with
its provenance (source ``provider_visit``, source id the visit, author the
provider), and the ledger history shows it as ``provider_visit``.

Only structured facts are accepted: the visit's category (one of Providers'
fixed categories), a follow-up date, and the provider's name. There is no
service catalogue yet, so ``services`` must be empty: a typed service label
or what was performed is the provider's own words too. The provider's free-text
notes stay with the visit (founder, 31 Oct 2026 13:10Z, superseding an earlier
"include": "it should stay guarded and only be shared at owner's approval"),
because barn staff and vets read the ledger but not the visit. A free-text
``result`` or ``follow_up`` is refused, and the history never shows one an
older entry may hold. Sharing notes with the owner's approval is Providers'
FF-46-R008-F1; Care adds a field for approved notes when that exists. One entry per (barn, visit,
horse), following the provider's result version: the same version again is a
replay (or refused if its facts differ); a newer version supersedes it and
keeps the earlier facts; a result corrected to one no longer complete is
retracted from the history (``retract_completed_visit``). Pass the visit's own
barn: a horse that has since left it is not found, and nothing is written.

Inert unless Providers calls it (Providers' own switch decides that).
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

COLLECTION = "horse_provider_visit_entries"
# Providers' visit categories (core/provider_visits.CATEGORIES; a test keeps the two equal).
CATEGORIES = ("vet", "farrier", "body_worker", "rehab", "other")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _bad(message: str) -> HTTPException:
    return HTTPException(422, {"code": "provider_visit_entry_invalid", "message": message})


def _text(value: Any, field: str, limit: int, *, required: bool) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise _bad(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise _bad(f"{field} must be text.")
    value = value.strip()
    if len(value) > limit:
        raise _bad(f"{field} must be at most {limit} characters.")
    return value


EARLIEST, LATEST = datetime(2000, 1, 1, tzinfo=timezone.utc), datetime(2100, 1, 1, tzinfo=timezone.utc)


def _instant(value: Any) -> str:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise _bad("completed_at must include a time zone offset.")
        parsed = parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        raise _bad("completed_at must be an ISO 8601 date and time.")
    if not EARLIEST <= parsed < LATEST:
        raise _bad("completed_at must be between 2000 and 2100.")
    return parsed.isoformat()


def _id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise _bad(f"{field} must be an id.")
    return value


def _key(barn_id: str, visit_id: str, horse_id: str) -> str:
    return "cpv_" + hashlib.sha256(json.dumps(["provider_visit", barn_id, visit_id, horse_id]).encode()).hexdigest()[:32]


def _follow_up(value: Any) -> Optional[Dict[str, Any]]:
    """A follow-up is a date, never free text. ``services`` is accepted only empty (no catalogue yet)."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"due_date", "services"}:
        raise _bad("follow_up is a due_date, not free text.")
    if value.get("services") not in (None, []):
        raise _bad("follow_up.services must be empty: there is no service catalogue to name from.")
    due = value.get("due_date")
    if due is None:
        return None
    try:
        if not isinstance(due, str) or not _DAY.match(due):
            raise ValueError
        parsed = date.fromisoformat(due)
    except ValueError:
        raise _bad("follow_up.due_date must be a date (YYYY-MM-DD).")
    if not EARLIEST.year <= parsed.year < LATEST.year:
        raise _bad("follow_up.due_date must be between 2000 and 2099.")
    return {"due_date": parsed.isoformat(), "services": []}


def public_follow_up(value: Any) -> Optional[Dict[str, Any]]:
    """The follow-up as the ledger shows it: its date only. Free text an older entry may hold is
    never shown."""
    if not isinstance(value, dict) or not isinstance(value.get("due_date"), str) or not _DAY.match(value["due_date"]):
        return None
    return {"due_date": value["due_date"], "services": []}


def _earlier(row: Dict[str, Any]) -> Dict[str, Any]:
    """One earlier version as kept in previous_versions: structured facts only."""
    return {**{k: row.get(k) for k in ("result_version", "completed_at", "retracted")}, **public_facts(row)}


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("id", "horse_id", "visit_id", "result_version", "provider_name", "completed_at", "retracted", "source")
    return {**{k: row.get(k) for k in keep}, **public_facts(row)}


def public_facts(row: Dict[str, Any]) -> Dict[str, Any]:
    """The visit facts any ledger reader sees: a known category, no services, the follow-up date.
    Text an older entry may hold is never shown."""
    return {"category": row.get("category") if row.get("category") in CATEGORIES else "other",
            "services": [], "follow_up": public_follow_up(row.get("follow_up"))}


async def record_completed_visit(db, *, barn_id: str, visit_id: str, horse_id: str, result_version: int,
                                 provider: Dict[str, Any], completed_at: str, category: str,
                                 services: Optional[List[str]] = None,
                                 result: Optional[str] = None,
                                 follow_up: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Record (or bring up to date) one horse's completed visit. Pass the visit's own barn: a horse no
    longer in that barn is 404 and nothing is written (another barn's staff never see the visit).
    ``result_version`` is the provider's result version: the same version again is a replay (or 409 if
    its facts differ); a newer one supersedes the entry, keeping the earlier facts in its history; an
    older one is a stale retry and changes nothing. ``result`` must be None: the provider's free-text
    notes stay with the visit."""
    if result is not None:
        raise HTTPException(422, {"code": "provider_visit_notes_guarded",
                                  "message": "A provider's notes stay with the visit; they are shared only with the "
                                             "owner's approval. Send result=None."})
    barn_id, horse_id = _id(barn_id, "barn_id"), _id(horse_id, "horse_id")
    visit_id = _id(visit_id, "visit_id")
    if not isinstance(result_version, int) or isinstance(result_version, bool) or result_version < 1:
        raise _bad("result_version must be a whole number from 1.")
    if not isinstance(provider, dict) or not provider.get("user_id"):
        raise _bad("provider names the provider's user_id and name.")
    if services not in (None, []):
        raise _bad("services must be empty: there is no service catalogue to name from.")
    if category not in CATEGORIES:
        raise _bad(f"category must be one of: {', '.join(CATEGORIES)}.")
    facts = {"category": category, "services": [],
             "follow_up": _follow_up(follow_up),
             "completed_at": _instant(completed_at)}
    name = _text(provider.get("name") or "Provider", "provider.name", 160, required=True)
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0, "id": 1})
    if not horse:
        raise HTTPException(404, "Horse not found")
    key = _key(barn_id, visit_id, horse_id)
    # A provider renaming their profile is the same entry.
    fingerprint = hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    for _ in range(3):
        prior = await db[COLLECTION].find_one({"_id": key})
        if prior is None:
            row = {"_id": key, "id": key, "barn_id": barn_id, "horse_id": horse_id, "visit_id": visit_id,
                   "result_version": result_version, **facts, "provider_user_id": str(provider["user_id"]),
                   "provider_name": name, "fingerprint": fingerprint, "retracted": False, "previous_versions": [],
                   "source": {"system": "provider_visit", "source_id": visit_id,
                              "author_user_id": str(provider["user_id"])},
                   "recorded_at": now}
            from pymongo.errors import DuplicateKeyError
            try:
                await db[COLLECTION].insert_one(dict(row))
            except DuplicateKeyError:
                continue  # the same call raced in: judge again
            return {"entry": view(row), "replayed": False}
        version = int(prior.get("result_version") or 0)
        if result_version < version:
            return {"entry": view(prior), "replayed": True, "stale": True}
        if result_version == version:
            if prior.get("retracted"):  # this version is the correction that took it out
                return {"entry": view(prior), "replayed": True, "stale": True}
            if prior.get("fingerprint") != fingerprint:
                raise HTTPException(409, {"code": "provider_visit_entry_changed",
                                          "message": "This result version was recorded with different details."})
            return {"entry": view(prior), "replayed": True}
        earlier = _earlier(prior)  # no free text carried forward, from this version or any before it
        moved = await db[COLLECTION].update_one(
            {"_id": key, "result_version": version},
            {"$set": {**facts, "result_version": result_version, "provider_name": name, "fingerprint": fingerprint,
                      "provider_user_id": str(provider["user_id"]),
                      "source": {"system": "provider_visit", "source_id": visit_id,
                                 "author_user_id": str(provider["user_id"])},
                      "retracted": False, "updated_at": now, "result": None,
                      "previous_versions": [*(_earlier(v) for v in prior.get("previous_versions") or []
                                              if isinstance(v, dict)), earlier]}})
        if moved.matched_count:
            return {"entry": view(await db[COLLECTION].find_one({"_id": key})), "replayed": False, "superseded": True}
    raise HTTPException(409, {"code": "provider_visit_entry_busy", "message": "This visit's entry is changing; retry."})


async def retract_completed_visit(db, *, barn_id: str, visit_id: str, horse_id: str,
                                  result_version: int) -> Dict[str, Any]:
    """A completed result was corrected to one that is no longer complete: the entry leaves the ledger
    history (its facts stay recorded). With no entry yet (the completion's own call is still on its way)
    a retracted placeholder is kept at this version, so that late completion lands as stale."""
    barn_id, horse_id, visit_id = _id(barn_id, "barn_id"), _id(horse_id, "horse_id"), _id(visit_id, "visit_id")
    if not isinstance(result_version, int) or isinstance(result_version, bool) or result_version < 1:
        raise _bad("result_version must be a whole number from 1.")
    key = _key(barn_id, visit_id, horse_id)
    now = datetime.now(timezone.utc).isoformat()
    for _ in range(3):
        prior = await db[COLLECTION].find_one({"_id": key})
        if prior is None:
            from pymongo.errors import DuplicateKeyError
            try:
                await db[COLLECTION].insert_one({
                    "_id": key, "id": key, "barn_id": barn_id, "horse_id": horse_id, "visit_id": visit_id,
                    "result_version": result_version, "retracted": True, "previous_versions": [],
                    "source": {"system": "provider_visit", "source_id": visit_id}, "recorded_at": now})
            except DuplicateKeyError:
                continue  # the completion raced in: judge again
            return {"entry": view(await db[COLLECTION].find_one({"_id": key})), "retracted": True}
        version = int(prior.get("result_version") or 0)
        if version > result_version:
            return {"entry": view(prior), "retracted": False}
        moved = await db[COLLECTION].update_one(
            {"_id": key, "result_version": prior.get("result_version")},
            {"$set": {"retracted": True, "result_version": result_version, "updated_at": now}})
        if moved.matched_count:
            return {"entry": view(await db[COLLECTION].find_one({"_id": key})), "retracted": True}
    raise HTTPException(409, {"code": "provider_visit_entry_busy", "message": "This visit's entry is changing; retry."})
