"""Event duties and the return checklist (FF-17-R009), behind ``TRAINING_FEATURES=events``.

One versioned duty record per event (``training_event_duties``):

* **Sections**, each switchable off by the trainer: arrival (check-in,
  warm-up, ring call), departure (pack) and home return (unload, feed,
  tack, trailer). Items can be edited per event.
* **Attendance rule**: ``none`` (no attendance asked), ``sections`` (a
  participant agrees to the sections they will attend) or ``whole_event``
  (only a whole-event agreement counts).
* **Agreements**: a participant (or staff for them) records the rider's
  attendance scope and, when the trainer set fee terms, the version of those
  terms they accepted.
* **Assignments**: each item goes to a current staff member, or to a rider
  whose agreement covers that section. The assignee is accountable.
* **Outcomes**: done or not done, with evidence, by the assignee's side or
  staff. An unfinished duty stays open: nothing closes it automatically, not
  even the event ending or being cancelled.

Fees: only a reference to the agreed terms and its version are kept. Nothing
here computes, charges or changes money; work fees follow the accepted terms
through Finance. Care tasks stay with Care: duties are event checklist
items, not Care tasks.

The terms' text can name an amount, so a family reads it, and signs, by the
rule for an event's money (``training_event_costs.payer_standing``): a
rider's current guardian until the rider is an adult and has taken over their
own billing, or an adult rider with no guardian for themselves. The family read
says so for each of the reader's riders (``my_riders``), from the same checks
the attendance write makes.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

DUTIES = "training_event_duties"
RULES = ("none", "sections", "whole_event")
OPEN, DONE, NOT_DONE = "open", "done", "not_done"
_KEY = re.compile(r"^[a-z0-9_]{1,40}$")
MAX_SECTIONS, MAX_ITEMS = 10, 30

DEFAULT_SECTIONS = [
    {"key": "arrival", "title": "Arrival", "enabled": True,
     "items": ["Check in with the show office", "Warm-up ready", "Ring call answered"]},
    {"key": "departure", "title": "Departure", "enabled": True, "items": ["Pack tack and equipment"]},
    {"key": "home_return", "title": "Home return", "enabled": True,
     "items": ["Unload horses", "Feed and water", "Put away tack", "Clean out the trailer"]},
]


def _te():
    from core import training_events as te
    return te


def _new_item(label: str, item_id: Optional[str] = None) -> Dict[str, Any]:
    return {"id": item_id or f"dty_{uuid.uuid4().hex[:12]}", "label": label, "assignee": None, "status": OPEN,
            "evidence": None, "outcome_by_user_id": None, "outcome_at": None}


def default_record(event: Dict[str, Any]) -> Dict[str, Any]:
    """The unsaved default. Its item ids are derived from the event, so every
    read before the first save shows the same ids."""
    def stable(key: str, index: int) -> str:
        return "dty_" + _te()._digest([event["id"], key, index])[:12]
    return {"event_id": event["id"], "barn_id": event["barn_id"], "version": 0, "attendance_rule": "none",
            "fee_terms": None, "agreements": {},
            "sections": [{"key": s["key"], "title": s["title"], "enabled": s["enabled"],
                          "items": [_new_item(label, stable(s["key"], i)) for i, label in enumerate(s["items"])]}
                         for s in DEFAULT_SECTIONS]}


def _clean_sections(value: Any, existing: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_SECTIONS:
        raise HTTPException(422, f"Give 1 to {MAX_SECTIONS} duty sections.")
    known = {s["key"]: s for s in existing}
    out, keys = [], set()
    for section in value:
        if not isinstance(section, dict) or set(section) - {"key", "title", "enabled", "items"}:
            raise HTTPException(422, "Each duty section has key, title, enabled and items only.")
        key = section.get("key")
        if not isinstance(key, str) or not _KEY.match(key) or key in keys:
            raise HTTPException(422, "Duty section keys must be unique lowercase letters, digits or '_'.")
        keys.add(key)
        if type(section.get("enabled", True)) is not bool:
            raise HTTPException(422, "enabled must be true or false.")
        items = section.get("items")
        if not isinstance(items, list) or len(items) > MAX_ITEMS:
            raise HTTPException(422, f"A duty section has at most {MAX_ITEMS} items.")
        old_items = {i["id"]: i for i in (known.get(key) or {}).get("items") or []}
        cleaned, ids = [], set()
        for item in items:
            if not isinstance(item, dict) or set(item) - {"id", "label"}:
                raise HTTPException(422, "Each duty item has id and label only.")
            label = item.get("label")
            if not isinstance(label, str) or not label.strip() or len(label.strip()) > 120:
                raise HTTPException(422, "Each duty item needs a label of at most 120 characters.")
            if item.get("id") is None:
                cleaned.append(_new_item(label.strip()))
                continue
            if not isinstance(item["id"], str) or item["id"] not in old_items or item["id"] in ids:
                raise HTTPException(422, "Unknown or repeated duty item id. Leave id empty to add an item.")
            ids.add(item["id"])
            cleaned.append({**old_items[item["id"]], "label": label.strip()})
        removed = [i for i in old_items.values() if i["id"] not in ids and (i.get("assignee") or i["status"] != OPEN)]
        if removed:
            raise _te()._changed("duty_in_use", "An assigned or recorded duty cannot be removed. Reassign or record it first.")
        title = section.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 80:
            raise HTTPException(422, "Each duty section needs a title.")
        if not section.get("enabled", True) and any(i.get("assignee") and i["status"] == OPEN for i in cleaned):
            raise _te()._changed("duty_in_use", "A section with open assigned duties cannot be switched off. "
                                                "Record or unassign them first.")
        out.append({"key": key, "title": title.strip(), "enabled": section.get("enabled", True), "items": cleaned})
    for key, old in known.items():
        if key not in keys and any(i.get("assignee") or i["status"] != OPEN for i in old["items"]):
            raise _te()._changed("duty_in_use", "A section with assigned or recorded duties cannot be removed.")
    return out


def covers(record: Dict[str, Any], agreement: Optional[Dict[str, Any]], section_key: str) -> bool:
    """Whether a rider's attendance agreement covers a section under the rule."""
    if record["attendance_rule"] == "none" or not agreement:
        return False
    fee = record.get("fee_terms")
    if fee and agreement.get("fee_terms_version") != fee["version"]:
        return False  # terms changed since they agreed: agree again before taking duties
    if record["attendance_rule"] == "whole_event":
        return agreement.get("scope") == "whole_event"
    return agreement.get("scope") == "whole_event" or section_key in (agreement.get("sections") or [])


async def _standing(db, user, event_id: str) -> Dict[str, str]:
    """For each of this family reader's riders: PAYS where they may read the work-fee terms and agree to attendance."""
    from core.training_event_costs import payer_standing
    return await payer_standing(db, user, event_id)


async def _not_open(db, event, record, rider_id: str) -> Optional[HTTPException]:
    """Why no attendance agreement can be recorded for this rider now, or None. The write raises it; the read's
    ``may_sign`` answers from it, so the two never disagree."""
    if not await _placed(db, event, rider_id):
        return HTTPException(422, "Only a rider with an entered or waitlisted place can agree to attend.")
    if record["attendance_rule"] == "none":
        return _te()._changed("attendance_not_asked", "This event does not ask for attendance.")
    return None


async def _placed(db, event, rider_id: str) -> bool:
    """A rider with an entered or waitlisted place (not interest or a pending request)."""
    te = _te()
    return bool(await db[te.ENTRIES].find_one({"event_id": event["id"], "barn_id": event["barn_id"], "rider_id": rider_id,
                                               "active": True, "state": {"$in": [te.ENTERED, te.WAITLISTED]}}, {"_id": 0, "id": 1}))


async def _staff_member(db, user, user_id: Any) -> str:
    """A current staff member of the barn (the accountable assignee)."""
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    from core.tenancy import resolve_barn_id
    if not isinstance(user_id, str):
        raise HTTPException(422, "Choose a staff member of this barn.")
    from core.barn_members import members  # call time: harnesses stub core modules
    if user_id not in await members(db, resolve_barn_id(user), STAFF_ASSIGNMENT_TARGET_ROLES, only=[user_id]):
        raise HTTPException(422, "Choose a current staff member of this barn.")
    return user_id


def _find_item(record, item_id):
    for section in record["sections"]:
        for item in section["items"]:
            if item["id"] == item_id:
                return section, item
    raise HTTPException(404, "Duty not found")


def summary(record: Dict[str, Any]) -> Dict[str, Any]:
    items = [i for s in record["sections"] if s["enabled"] for i in s["items"]]
    return {"open": sum(1 for i in items if i["status"] == OPEN), "done": sum(1 for i in items if i["status"] == DONE),
            "not_done": sum(1 for i in items if i["status"] == NOT_DONE),
            "unassigned": sum(1 for i in items if not i.get("assignee"))}


# ------------------------------------------------------------------ service

async def _load(db, user, event_id: str):
    te = _te()
    event = await te._event(db, user, te._id(event_id, "event_id"))
    record = await db[DUTIES].find_one({"event_id": event["id"], "barn_id": event["barn_id"]}, {"_id": 0})
    return event, record or default_record(event)


def _staff_view(record) -> Dict[str, Any]:
    return {k: record.get(k) for k in ("event_id", "version", "attendance_rule", "fee_terms", "fee_terms_history", "sections", "agreements")} | {
        "summary": summary(record)}


async def duties_view(db, user, event_id: str) -> Dict[str, Any]:
    te = _te()
    await te.require_family_read(db, user)
    event, record = await _load(db, user, event_id)
    if te.is_staff(user):
        return _staff_view(record)
    if event["status"] == te.DRAFT:
        raise HTTPException(404, "Event not found")
    own = await te._own_rider_ids(db, user)
    mine = []
    for section in record["sections"]:
        if not section["enabled"]:
            continue
        for item in section["items"]:
            assignee = item.get("assignee") or {}
            if assignee.get("rider_id") in own:
                mine.append({"section": section["title"], "id": item["id"], "label": item["label"], "status": item["status"],
                             "rider_id": assignee["rider_id"]})
    # The attendance write refuses a withdrawal while the rider holds a duty in any section, switched off or not. An
    # outcome is never undone and a duty that has one can't be unassigned, so a recorded duty keeps the agreement.
    blocked: Dict[str, str] = {}
    for section in record["sections"]:
        for item in section["items"]:
            rid = (item.get("assignee") or {}).get("rider_id")
            if rid in own:
                if item["status"] != OPEN:
                    blocked[rid] = "recorded_duty"
                else:
                    blocked.setdefault(rid, "assigned_duty")
    from core.training_event_costs import NEEDS_OWN_BILLING, PAYS
    standing = await _standing(db, user, event["id"])
    signs_for = {rid for rid, how in standing.items() if how == PAYS}
    terms = record.get("fee_terms")
    return {"event_id": record["event_id"], "version": record["version"], "attendance_rule": record["attendance_rule"],
            # Withheld, not absent: a reader who may not read the terms is told there are some.
            "fee_terms": terms if signs_for else None, "fee_terms_withheld": bool(terms) and not signs_for,
            "my_riders": {rid: {"may_read_fee_terms": rid in signs_for,
                                "may_sign": rid in signs_for and await _not_open(db, event, record, rid) is None,
                                "needs_own_billing": standing.get(rid) == NEEDS_OWN_BILLING}
                          for rid in sorted(own)},
            "sections": [{"key": s["key"], "title": s["title"]} for s in record["sections"] if s["enabled"]],
            # Which terms version an agreement was for is the terms' business: only their readers get it.
            "my_agreements": {rid: a if rid in signs_for else {k: v for k, v in a.items() if k != "fee_terms_version"}
                              for rid, a in (record.get("agreements") or {}).items() if rid in own},
            "withdrawal_blocked": blocked, "my_duties": mine}


async def _duty_step(db, user, event_id: str, body: Dict[str, Any], op: str, decide, *, staff_only: bool = True) -> Dict[str, Any]:
    te = _te()
    from core.permissions import require_permission
    if staff_only:
        require_permission(user, "training:write")
    else:
        await te.require_family_read(db, user)
    request_id = te.request_id_of(body.get("request_id"))
    version = te._version(body)
    event, record = await _load(db, user, event_id)
    body_hash = te._digest([op, body])
    if event["status"] == te.DRAFT and not te.is_staff(user):
        raise HTTPException(404, "Event not found")
    if te._logged(record, request_id, body_hash):
        return await duties_view(db, user, event["id"])
    if version != record["version"]:
        raise te._changed("duties_changed", "The event's duties changed. Review them again.")
    changes = await decide(event, record)
    now = te._now()
    from pymongo.errors import DuplicateKeyError
    await db[DUTIES].create_index([("event_id", 1)], unique=True, name="training_event_duties_one_per_event")
    first = record["version"] == 0
    update = {"$set": {**changes, "updated_at": now, "updated_by_user_id": user.get("id")}, "$inc": {"version": 1},
              "$push": te._push_log(te._log_entry(request_id, op, user, body_hash))}
    if first:
        # The first save stores the default (with its stable ids) plus this change.
        update["$setOnInsert"] = {k: v for k, v in record.items() if k in ("attendance_rule", "fee_terms", "agreements", "sections")
                                  and k not in changes}
    try:
        result = await db[DUTIES].update_one(
            # A first save matches no existing record, so a concurrent first
            # save loses on the unique index instead of overwriting.
            {"event_id": event["id"], "barn_id": event["barn_id"],
             **({"version": {"$exists": False}} if first else {"version": record["version"]})},
            update, upsert=first)
    except DuplicateKeyError:
        raise te._changed("duties_changed", "The event's duties changed. Review them again.") from None
    if not (result.modified_count == 1 or result.upserted_id):
        raise te._changed("duties_changed", "The event's duties changed. Review them again.")
    return await duties_view(db, user, event["id"])


async def set_plan(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()

    async def decide(event, record):
        if event["status"] == te.CANCELLED:
            raise te._changed("event_cancelled", "This event is cancelled.")
        changes: Dict[str, Any] = {}
        if "sections" in body:
            changes["sections"] = _clean_sections(body["sections"], record["sections"])
        if "attendance_rule" in body:
            changes["attendance_rule"] = te._choice(body["attendance_rule"], "attendance_rule", RULES)
        if "fee_terms_reference" in body:
            reference = te._text(body["fee_terms_reference"], "fee_terms_reference", 300)
            old = record.get("fee_terms") or {}
            if reference is None:
                changes["fee_terms"] = None
            elif reference != old.get("reference"):
                # A changed reference is new terms: earlier acceptances no longer
                # count. Versions only ever increase, even across clearing, and
                # every version's text is kept.
                counter = (record.get("fee_terms_counter") or 0) + 1
                changes["fee_terms"] = {"reference": reference, "version": counter}
                changes["fee_terms_counter"] = counter
                changes["fee_terms_history"] = list(record.get("fee_terms_history") or []) + [
                    {"version": counter, "reference": reference, "set_by_user_id": user.get("id"), "at": te._now()}]
        return changes
    return await _duty_step(db, user, event_id, body, "plan", decide)


async def record_agreement(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A rider's attendance scope, recorded by their family or by staff."""
    te = _te()
    rider_id = te._id(body.get("rider_id"), "rider_id")
    scope = te._choice(body.get("scope"), "scope", ("whole_event", "sections", "withdrawn"))

    async def decide(event, record):
        staff = te.is_staff(user)
        if not staff:
            if rider_id not in await te._own_rider_ids(db, user):
                raise HTTPException(404, "Rider not found")
            from core.training_event_costs import NEEDS_OWN_BILLING, PAYS
            how = (await _standing(db, user, event["id"])).get(rider_id)
            if how != PAYS:
                raise HTTPException(403, "A guardian agrees for a rider until the rider is an adult and has taken over their own billing."
                                    + (" Ask your barn to send you a billing responsibility. You accept it on My Bills."
                                       if how == NEEDS_OWN_BILLING else ""))
        agreements = dict(record.get("agreements") or {})
        if scope == "withdrawn":
            if any((i.get("assignee") or {}).get("rider_id") == rider_id for s in record["sections"] for i in s["items"]):
                raise te._changed("agreement_in_use", "This rider has assigned duties. Unassign them before withdrawing the agreement.")
            agreements.pop(rider_id, None)
            return {"agreements": agreements}
        refused = await _not_open(db, event, record, rider_id)
        if refused:
            raise refused
        sections = body.get("sections") or []
        enabled = {s["key"] for s in record["sections"] if s["enabled"]}
        if scope == "sections" and (not isinstance(sections, list) or not sections
                                    or any(not isinstance(k, str) or k not in enabled for k in sections)):
            raise HTTPException(422, "Choose the event's sections to attend.")
        fee = record.get("fee_terms")
        if fee:
            if staff:
                raise te._changed("family_accepts_terms", "The rider's family accepts the work-fee terms themselves.")
            if type(body.get("fee_terms_version")) is not int or body.get("fee_terms_version") != fee["version"]:
                raise te._changed("fee_terms_changed", "Review and accept the current work-fee terms first.")
        agreements[rider_id] = {"scope": scope, "sections": sorted(set(sections)) if scope == "sections" else [],
                                "fee_terms_version": fee["version"] if fee else None,
                                "agreed_by_user_id": user.get("id"), "agreed_by_role": "staff" if staff else "family", "at": te._now()}
        return {"agreements": agreements}
    return await _duty_step(db, user, event_id, body, f"agreement:{rider_id}", decide, staff_only=False)


async def assign(db, user, event_id: str, item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    assignee = body.get("assignee")

    async def decide(event, record):
        if event["status"] == te.CANCELLED:
            raise te._changed("event_cancelled", "This event is cancelled.")
        sections = [dict(s, items=[dict(i) for i in s["items"]]) for s in record["sections"]]
        section, item = _find_item({"sections": sections}, item_id)
        if not section["enabled"]:
            raise te._changed("section_off", "This duty section is switched off.")
        if item["status"] != OPEN:
            raise te._changed("duty_recorded", "This duty already has an outcome.")
        if assignee is None:
            item["assignee"] = None
        elif isinstance(assignee, dict) and set(assignee) == {"user_id"}:
            item["assignee"] = {"user_id": await _staff_member(db, user, assignee["user_id"])}
        elif isinstance(assignee, dict) and set(assignee) == {"rider_id"}:
            agreement = (record.get("agreements") or {}).get(assignee["rider_id"])
            if not covers(record, agreement, section["key"]) or not await _placed(db, event, assignee["rider_id"]):
                raise te._changed("attendance_not_agreed", "This rider has not agreed to attend this part of the event.")
            # The terms this duty was taken under, kept with the duty.
            item["assignee"] = {"rider_id": assignee["rider_id"], "fee_terms_version": agreement.get("fee_terms_version")}
        else:
            raise HTTPException(422, "Assign to {user_id} for staff or {rider_id} for an attending rider.")
        return {"sections": sections}
    return await _duty_step(db, user, event_id, body, f"assign:{item_id}", decide)


async def record_outcome(db, user, event_id: str, item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    status = te._choice(body.get("status"), "status", (DONE, NOT_DONE))
    evidence = te._text(body.get("evidence"), "evidence", 500, required=status == NOT_DONE)

    async def decide(event, record):
        sections = [dict(s, items=[dict(i) for i in s["items"]]) for s in record["sections"]]
        _, item = _find_item({"sections": sections}, item_id)
        assignee = item.get("assignee") or {}
        if not assignee:
            raise te._changed("duty_unassigned", "Assign this duty before recording what happened.")
        if not te.is_staff(user):
            if assignee.get("rider_id") not in await te._own_rider_ids(db, user):
                raise HTTPException(404, "Duty not found")
        if item["status"] != OPEN and not te.is_staff(user):
            raise te._changed("duty_recorded", "This duty already has an outcome; staff can correct it.")
        if item["status"] != OPEN:
            item["previous_outcomes"] = list(item.get("previous_outcomes") or []) + [
                {k: item.get(k) for k in ("status", "evidence", "outcome_by_user_id", "outcome_at")}]
        item.update(status=status, evidence=evidence, outcome_by_user_id=user.get("id"), outcome_at=te._now())
        return {"sections": sections}
    return await _duty_step(db, user, event_id, body, f"outcome:{item_id}", decide, staff_only=False)
