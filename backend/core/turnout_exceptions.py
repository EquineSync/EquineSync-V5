"""FF-09-R004 PR 1: a horse held inside for one turnout, with its reason and a direct manager contact.

Behind ``CARE_TURNOUT_EXCEPTIONS_ENABLED``. Off, a turnout record is stored as sent, as before.

The row: "Performer sees planned destination, group, gear and bring-in instruction, then records each horse actual
move and gear outcomes. Plan editing remains QR094 authority. A one-occurrence hold/substitute with reason does not
alter standing group/housing plan." Its AC004: a horse held inside for missing required gear after a direct manager
contact, with Need help off, creates no move, leaves the horse where it is and the standing plan unchanged, and keeps
the exception, action, reason and contact on an inspectable record.

With the switch on, a turnout record that sends ``payload_actual.horse_results`` is checked here before it is stored
(core/turnout_recording.record, every path: complete, bulk complete, a member's report approved is not checked):

* every horse on the task once, and no other;
* each one either moved, with its gear outcome, or held inside, with a typed reason and no gear outcome;
* a held horse or a substitute says what was decided, what was done and why;
* the outcome matches: ``done`` when every horse moved, ``partial`` when some were held, ``skipped`` when all were;
* a manager contact (``payload_actual.manager_contact``) only with a horse held inside: by phone or in person, who
  (a person in this barn, or a name), when (not in the future) and what was said. Need help need not be on.

The contact is kept on the completion as ``turnout_contact``, with the person read from this barn. Nothing here moves
a horse or writes the plan: a turnout record never did either, and a held horse is not recorded as moved.

A record sent with no per-horse results (Today's Tasks' quick done or skip) is stored as before. A retry of a record
already stored is answered by the recorder's own replay, before any check here.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

SWITCH = "CARE_TURNOUT_EXCEPTIONS_ENABLED"
GEAR_OUTCOMES = ("as_instructed", "substitute", "not_required")
HELD_REASONS = ("missing_required_gear", "other")
CONTACT_METHODS = ("phone", "in_person")
EXPLANATION = ("determination", "action_taken", "reason")
RESULT_FIELDS = frozenset({"horse_id", "moved", "gear_outcome", "held", "held_reason"})
CONTACT_FIELDS = frozenset({"method", "contacted_user_id", "contacted_name", "contacted_at", "outcome"})
FUTURE_TOLERANCE = timedelta(minutes=5)
OUTCOME_LIMIT = 1000
NAME_LIMIT = 120
EXPLANATION_LIMIT = 1500

EACH_HORSE = "Record what happened for each horse on this turnout, once each."
RESULT_FIELD = "A horse's result has a detail this record does not keep."
MOVED_OR_HELD = "Say for each horse whether it made this move or was held inside, not both."
GEAR = "Choose the gear outcome for each horse that made this move."
HELD_GEAR = "A horse held inside has no gear outcome for this move."
HELD_REASON = "Choose why the horse was held inside."
SAY_WHY = "Say what was decided, what was done and why, for a horse held inside or a substitute."
OUTCOME = ("This record's outcome must say what happened: done when every horse moved, partial when some were held "
           "inside, skipped when all were.")
CONTACT_HELD = "A manager contact is kept only with a horse held inside."
CONTACT_FIELD = "This manager contact has a detail the record does not keep."
CONTACT_METHOD = "Say how the manager was contacted: by phone or in person."
CONTACT_WHO = "Name who was contacted."
CONTACT_BARN = "That person is not in this barn."
CONTACT_WHEN = "Say when the manager was contacted, with its time zone, and not in the future."
CONTACT_SAID = "Say what the manager said, in at most 1000 characters."


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(SWITCH) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _refuse(message: str):
    raise HTTPException(422, message)


def _said(value: Any, limit: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def _outcome_for(results: List[Dict[str, Any]], linked: List[str]) -> str:
    """Check each horse's result and answer the outcome it makes."""
    if not isinstance(results, list) or not all(isinstance(row, dict) for row in results):
        _refuse(EACH_HORSE)
    ids = [row.get("horse_id") for row in results]
    if not all(isinstance(horse_id, str) for horse_id in ids):
        _refuse(EACH_HORSE)
    if len(set(ids)) != len(ids) or set(ids) != set(linked) or len(ids) != len(linked):
        _refuse(EACH_HORSE)
    held = 0
    for row in results:
        if set(row) - RESULT_FIELDS:
            _refuse(RESULT_FIELD)
        moved, is_held = row.get("moved", False), row.get("held", False)
        if not isinstance(moved, bool) or not isinstance(is_held, bool) or moved == is_held:
            _refuse(MOVED_OR_HELD)
        if moved:
            if "held_reason" in row:
                _refuse(MOVED_OR_HELD)
            if row.get("gear_outcome") not in GEAR_OUTCOMES:
                _refuse(GEAR)
            continue
        held += 1
        if "gear_outcome" in row:
            _refuse(HELD_GEAR)
        if row.get("held_reason") not in HELD_REASONS:
            _refuse(HELD_REASON)
    return "done" if held == 0 else "skipped" if held == len(results) else "partial"


def _instant(value: Any, now: datetime) -> str:
    if not isinstance(value, str):
        _refuse(CONTACT_WHEN)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        _refuse(CONTACT_WHEN)
    if parsed.tzinfo is None or parsed.utcoffset() is None or parsed > now + FUTURE_TOLERANCE:
        _refuse(CONTACT_WHEN)
    return parsed.astimezone(timezone.utc).isoformat()


async def _contact(db, barn_id: str, contact: Any, now: datetime) -> Dict[str, Any]:
    if not isinstance(contact, dict):
        _refuse(CONTACT_FIELD)
    if set(contact) - CONTACT_FIELDS:
        _refuse(CONTACT_FIELD)
    if contact.get("method") not in CONTACT_METHODS:
        _refuse(CONTACT_METHOD)
    user_id, name = contact.get("contacted_user_id"), contact.get("contacted_name")
    if user_id is not None and (not isinstance(user_id, str) or not 1 <= len(user_id) <= 128):
        _refuse(CONTACT_WHO)
    if name is not None and (not isinstance(name, str) or len(name) > NAME_LIMIT):
        _refuse(CONTACT_WHO)
    name = (name or "").strip() or None
    if not user_id and not name:
        _refuse(CONTACT_WHO)
    contacted_at = _instant(contact.get("contacted_at"), now)
    if not _said(contact.get("outcome"), OUTCOME_LIMIT):
        _refuse(CONTACT_SAID)
    person = None
    if user_id:
        found = await db.users.find_one({"id": user_id, "barn_id": barn_id},
                                        {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1})
        if found is None:
            _refuse(CONTACT_BARN)
        person = {"user_id": found["id"], "name": found.get("full_name") or found.get("email"),
                  "role": found.get("role")}
    return {"method": contact["method"], "contacted": person, "contacted_name": name,
            "contacted_at": contacted_at, "outcome": contact["outcome"].strip()}


async def check(db, barn_id: str, task: Dict[str, Any], body, *, now: Optional[datetime] = None
                ) -> Optional[Dict[str, Any]]:
    """Refuse (422) a turnout record whose per-horse results don't say what happened; answer the contact to keep."""
    actual = body.payload_actual or {}
    if "horse_results" not in actual:
        if "manager_contact" in actual:
            _refuse(CONTACT_HELD)
        return None
    linked = list(dict.fromkeys(task.get("linked_horse_ids") or []))
    expected = _outcome_for(actual["horse_results"], linked)
    rows = actual["horse_results"]
    substitute = any(row.get("gear_outcome") == "substitute" for row in rows)
    if (expected != "done" or substitute) and not all(_said(actual.get(key), EXPLANATION_LIMIT) for key in EXPLANATION):
        _refuse(SAY_WHY)
    if body.outcome != expected:
        _refuse(OUTCOME)
    if "manager_contact" not in actual:
        return None
    if expected == "done":
        _refuse(CONTACT_HELD)
    return await _contact(db, barn_id, actual["manager_contact"], now or datetime.now(timezone.utc))
