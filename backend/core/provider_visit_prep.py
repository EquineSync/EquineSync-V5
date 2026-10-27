"""Visit prep: what happens before a provider's visit (FF-26-R004).
Behind ``PROVIDER_FEATURES=visit_prep``.

A provider keeps reusable **"Before the visit"** templates. Each item is one of:

* ``task``: something a person at the barn does (bring the horse in, clean
  the feet, have the Coggins to hand). It is assigned to one current person
  and that person records what actually happened: ``done``, ``not_done`` or
  ``not_needed``, with an optional note.
* ``readiness``: a question about the horse (has it eaten this morning?),
  answered ``yes``, ``no`` or ``unknown`` by the owner or the barn's staff.
* ``reminder``: information only, with no outcome. A medication named in a
  visit-prep item is always a reminder: nothing here prepares or records a dose.

Applying a template to a horse and a day makes a visit-prep list. It is
optional: nobody is required to use one, and nothing follows from leaving it
unanswered.

The view keeps three people apart: the **service professional** (the provider
who made the list), the **performer** of each task (whoever recorded it,
which must be its assignee), and whoever answered each readiness question.

Separation from Care (agreed with the Care session, 26 Oct 2026): a visit-prep
item never completes, skips or changes a care task (``tasks``,
``task_completions``), never writes ``medication_logs`` or
``care_preparations``, and never counts as fed, medicated or care done. It
uses its own collections and the ``provider.visit_prep.*`` audit actions.

Assignees come from the people provider messaging may write to about the
horse (owner, trainer, the barn's admin and managers), must be current
accounts, and are never minors. They are rechecked when they record.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import provider_features
from core import provider_messaging as pm
from core.account_memberships import principal_is_current
from core.minor_communication import resolve_minor_recipients

FEATURE = "visit_prep"
TEMPLATES = "provider_visit_prep_templates"
LISTS = "provider_visit_prep_lists"
CAPABILITY = "client_notes"
KINDS = ("task", "readiness", "reminder")
TASK_OUTCOMES = ("done", "not_done", "not_needed")
READINESS_ANSWERS = ("yes", "no", "unknown")
MAX_ITEMS = 25
_PRINCIPAL = {"_id": 0, "id": 1, "role": 1, "barn_id": 1, "account_status": 1, "status": 1,
              "role_status": 1, "disabled": 1}


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _day(value: Any) -> str:
    try:
        parsed = date.fromisoformat(str(value).strip())
    except (ValueError, TypeError):
        raise HTTPException(422, "day must be a date (YYYY-MM-DD)") from None
    if not 2000 <= parsed.year < 2100:
        raise HTTPException(422, "day must be between 2000 and 2099")
    return parsed.isoformat()


def _items(raw: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ITEMS:
        raise HTTPException(422, f"A template has 1 to {MAX_ITEMS} items.")
    out = []
    for i, item in enumerate(raw):
        label = str((item or {}).get("label") or "").strip()
        kind = (item or {}).get("kind")
        if not label or kind not in KINDS:
            raise HTTPException(422, f"Each item needs a label and a kind: {', '.join(KINDS)}.")
        out.append({"key": f"i{i + 1}", "label": label[:200], "kind": kind})
    return out


async def create_template(db, user, *, name: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    title = (name or "").strip()
    if not title:
        raise HTTPException(422, "Name the template.")
    ts = _now()
    row = {"id": f"pvpt_{uuid.uuid4().hex[:24]}", "provider_user_id": user.get("id"), "name": title[:120],
           "items": _items(items), "archived": False, "created_at": ts}
    await db[TEMPLATES].insert_one(dict(row))
    return {k: v for k, v in row.items() if k != "_id"}


async def list_templates(db, user) -> List[Dict[str, Any]]:
    return await db[TEMPLATES].find({"provider_user_id": user.get("id"), "archived": False}, {"_id": 0}) \
        .sort("created_at", -1).to_list(200)


async def apply_template(db, user, *, template_id: str, horse_id: str, day: str,
                         assignments: Dict[str, str]) -> Dict[str, Any]:
    template = await db[TEMPLATES].find_one({"id": template_id, "provider_user_id": user.get("id"),
                                             "archived": False}, {"_id": 0})
    if not template:
        raise HTTPException(404, "Template not found")
    scope = await pm.recipients_for_horse(db, user, horse_id)  # raises unless the provider holds a grant
    horse = scope["horse"]
    allowed = set(scope["recipient_ids"])
    tasks = {i["key"] for i in template["items"] if i["kind"] == "task"}
    assignments = dict(assignments or {})
    if set(assignments) - tasks:
        raise HTTPException(422, "Only task items are assigned.")
    if set(assignments) != tasks:
        raise HTTPException(422, "Assign every task item to someone.")
    people = set(assignments.values())
    if people - allowed:
        raise HTTPException(403, "An assignee is not connected to this horse.")
    rows = await db.users.find({"id": {"$in": sorted(people)}}, _PRINCIPAL).to_list(len(people) or 1)
    if {r["id"] for r in rows if principal_is_current(r)} != people:
        raise HTTPException(409, "An assignee's account is not active.")
    if people and await resolve_minor_recipients(db, barn_id=horse.get("barn_id"), user_ids=sorted(people)):
        raise HTTPException(422, "Visit prep tasks are not assigned to a minor.")
    ts = _now()
    row = {
        "id": f"pvpl_{uuid.uuid4().hex[:24]}", "template_id": template_id, "template_name": template["name"],
        "provider_user_id": user.get("id"), "provider_name": user.get("full_name") or user.get("email"),
        "horse_id": horse["id"], "horse_name": horse.get("name"), "barn_id": horse.get("barn_id"),
        "day": _day(day), "created_at": ts, "status": "open",
        "items": [{**i, "assignee_user_id": assignments.get(i["key"]), "outcome": None, "answer": None,
                   "note": None, "recorded_by": None, "recorded_at": None} for i in template["items"]],
    }
    await db[LISTS].insert_one(dict(row))
    return view(row)


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    """Professional, performers and readiness answers kept apart."""
    items = row.get("items") or []
    return {
        **{k: row.get(k) for k in ("id", "template_name", "horse_id", "horse_name", "barn_id", "day", "status",
                                   "created_at")},
        "label": "Visit prep",
        "professional": {"user_id": row.get("provider_user_id"), "name": row.get("provider_name")},
        "tasks": [{k: i.get(k) for k in ("key", "label", "assignee_user_id", "outcome", "note", "recorded_by",
                                         "recorded_at")} for i in items if i["kind"] == "task"],
        "readiness": [{k: i.get(k) for k in ("key", "label", "answer", "note", "recorded_by", "recorded_at")}
                      for i in items if i["kind"] == "readiness"],
        "reminders": [{k: i.get(k) for k in ("key", "label")} for i in items if i["kind"] == "reminder"],
    }


async def list_for_provider(db, user) -> List[Dict[str, Any]]:
    rows = await db[LISTS].find({"provider_user_id": user.get("id")}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return [view(r) for r in rows]


async def list_for_horse(db, horse: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[LISTS].find({"horse_id": horse.get("id"), "barn_id": horse.get("barn_id")},
                                {"_id": 0}).sort("day", -1).to_list(200)
    return [view(r) for r in rows]


async def _still_connected(db, uid: str, horse: Dict[str, Any]) -> bool:
    me = await db.users.find_one({"id": uid}, _PRINCIPAL)
    if not principal_is_current(me):
        return False
    if await resolve_minor_recipients(db, barn_id=horse.get("barn_id"), user_ids=[uid]):
        return False
    if uid in (horse.get("owner_id"), horse.get("trainer_id")):
        return True
    return me.get("barn_id") == horse.get("barn_id") and me.get("role") in pm.RECIPIENT_ROLES


async def record(db, user, horse: Dict[str, Any], list_id: str, key: str, *, value: str,
                 note: Optional[str]) -> Dict[str, Any]:
    row = await db[LISTS].find_one({"id": list_id, "horse_id": horse.get("id"), "barn_id": horse.get("barn_id")},
                                   {"_id": 0})
    if not row:
        raise HTTPException(404, "Visit prep not found")
    item = next((i for i in row["items"] if i["key"] == key), None)
    if not item:
        raise HTTPException(404, "Item not found")
    uid = user.get("id")
    if item["kind"] == "reminder":
        raise HTTPException(422, "A reminder has nothing to record.")
    if not await _still_connected(db, uid, horse):
        raise HTTPException(403, "You are not connected to this horse.")
    if item["kind"] == "task":
        if item.get("assignee_user_id") != uid:
            raise HTTPException(403, "Only the person this task is assigned to records it.")
        if value not in TASK_OUTCOMES:
            raise HTTPException(422, f"outcome must be one of: {', '.join(TASK_OUTCOMES)}")
        field = "outcome"
    else:
        if value not in READINESS_ANSWERS:
            raise HTTPException(422, f"answer must be one of: {', '.join(READINESS_ANSWERS)}")
        field = "answer"
    ts = _now()
    result = await db[LISTS].update_one(
        {"id": list_id, "items": {"$elemMatch": {"key": key, "recorded_at": item.get("recorded_at")}}},
        {"$set": {f"items.$.{field}": value, "items.$.note": (note or "").strip()[:500] or None,
                  "items.$.recorded_by": uid, "items.$.recorded_at": ts}})
    if result.matched_count != 1:
        raise HTTPException(409, "This item changed. Reload it and try again.")
    return view(await db[LISTS].find_one({"id": list_id}, {"_id": 0}))
