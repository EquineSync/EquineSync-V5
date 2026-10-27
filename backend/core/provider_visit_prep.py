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
accounts, are never minors and never provider accounts. They are rechecked
when they record. Readiness answers are refused from minors too: a minor's
side of a provider's work goes through a guardian, which is not built here.

A custodian the owner removed from the horse (FD-27) is never an assignee,
cannot record, and gets the same 404 as a horse in another barn.

A list lives only while its provider holds an active grant for the horse:
the provider stops seeing it, and nobody records on it, once the grant ends.
Re-recording an item needs the ``recorded_at`` the person last saw, and the
previous answer is kept in the item's ``history``.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import provider_features
from core import provider_messaging as pm
from core.account_memberships import principal_is_current
from core.horse_ledger_grants import is_removed_custodian
from core.leasee_grants import TRAINER_FIELDS, is_owner_of
from core.minor_communication import resolve_minor_recipients
from core.provider_access import is_provider_user, provider_grants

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


async def ensure_indexes(db) -> None:
    """Idempotent; called before each write so lifespan.py needs no edit."""
    await db[TEMPLATES].create_index("id", unique=True, name="provider_visit_prep_templates_id")
    await db[TEMPLATES].create_index([("provider_user_id", 1), ("created_at", -1)],
                                     name="provider_visit_prep_templates_by_provider")
    await db[LISTS].create_index("id", unique=True, name="provider_visit_prep_lists_id")
    await db[LISTS].create_index([("provider_user_id", 1), ("created_at", -1)],
                                 name="provider_visit_prep_lists_by_provider")
    await db[LISTS].create_index([("horse_id", 1), ("barn_id", 1), ("day", -1)],
                                 name="provider_visit_prep_lists_by_horse")


async def _granted(db, provider_user_id: Optional[str], horse_id: Optional[str]) -> bool:
    """The same grant sources apply used (core/provider_access.provider_grants):
    assignment rows in every shape, FD-27 ledger grants, categories, disabled barns."""
    provider = provider_user_id and await db.users.find_one({"id": provider_user_id}, {"_id": 0})
    return bool(provider and any(g.get("horse_id") == horse_id for g in await provider_grants(db, provider)))


def _items(raw: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ITEMS:
        raise HTTPException(422, f"A template has 1 to {MAX_ITEMS} items.")
    out = []
    for i, item in enumerate(raw):
        item = item if isinstance(item, dict) else {}
        label = item.get("label").strip() if isinstance(item.get("label"), str) else ""
        kind = item.get("kind")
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
    await ensure_indexes(db)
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
    items = [i for i in template.get("items") or [] if isinstance(i, dict) and i.get("key") and i.get("kind") in KINDS]
    tasks = {i["key"] for i in items if i["kind"] == "task"}
    assignments = dict(assignments or {})
    if set(assignments) != tasks:
        raise HTTPException(422, "Assign each task item, and only task items, to someone.")
    people = set(assignments.values())
    # The provider's horse view drops the barn's access bookkeeping, so read the fence from the horse row.
    fence = await db.horses.find_one({"id": horse["id"]}, {"_id": 0, "removed_custodian_user_ids": 1}) or {}
    if any(is_removed_custodian({"id": p}, fence) for p in people):
        raise HTTPException(403, "An assignee was removed from this horse by its owner.")
    if people - allowed:
        raise HTTPException(403, "An assignee is not connected to this horse.")
    rows = await db.users.find({"id": {"$in": sorted(people)}}, _PRINCIPAL).to_list(len(people) or 1)
    if {r["id"] for r in rows if principal_is_current(r)} != people:
        raise HTTPException(409, "An assignee's account is not active.")
    if any(is_provider_user(r) for r in rows):
        raise HTTPException(422, "Visit prep tasks are assigned to the horse's people, not to a provider account.")
    if people and await resolve_minor_recipients(db, barn_id=horse.get("barn_id"), user_ids=sorted(people)):
        raise HTTPException(422, "Visit prep tasks are not assigned to a minor.")
    ts = _now()
    row = {
        "id": f"pvpl_{uuid.uuid4().hex[:24]}", "template_id": template_id, "template_name": template["name"],
        "provider_user_id": user.get("id"), "provider_name": user.get("full_name") or user.get("email"),
        "horse_id": horse["id"], "horse_name": horse.get("name"), "barn_id": horse.get("barn_id"),
        "day": _day(day), "created_at": ts, "status": "open",
        "items": [{**i, "assignee_user_id": assignments.get(i["key"]), "outcome": None, "answer": None,
                   "note": None, "recorded_by": None, "recorded_at": None, "history": []} for i in items],
    }
    await ensure_indexes(db)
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
                                         "recorded_at", "history")} for i in items if i.get("kind") == "task"],
        "readiness": [{k: i.get(k) for k in ("key", "label", "answer", "note", "recorded_by", "recorded_at",
                                             "history")} for i in items if i.get("kind") == "readiness"],
        "reminders": [{k: i.get(k) for k in ("key", "label")} for i in items if i.get("kind") == "reminder"],
    }


async def list_for_provider(db, user) -> List[Dict[str, Any]]:
    """Only lists on horses the provider still holds an active grant for."""
    uid = user.get("id")
    granted = sorted({g["horse_id"] for g in await provider_grants(db, user)})
    rows = await db[LISTS].find({"provider_user_id": uid, "horse_id": {"$in": granted}},
                                {"_id": 0}).sort("created_at", -1).to_list(200)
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
    if is_owner_of(me, horse) or any(horse.get(f) == uid for f in TRAINER_FIELDS):
        return True
    return me.get("barn_id") == horse.get("barn_id") and me.get("role") in pm.RECIPIENT_ROLES


async def record(db, user, horse: Dict[str, Any], list_id: str, key: str, *, value: str,
                 note: Optional[str], expected_recorded_at: Optional[str] = None) -> Dict[str, Any]:
    row = await db[LISTS].find_one({"id": list_id, "horse_id": horse.get("id"), "barn_id": horse.get("barn_id")},
                                   {"_id": 0})
    if not row:
        raise HTTPException(404, "Visit prep not found")
    item = next((i for i in row.get("items") or [] if isinstance(i, dict) and i.get("key") == key), None)
    if not item or item.get("kind") not in KINDS:
        raise HTTPException(404, "Item not found")
    uid = user.get("id")
    if not await _granted(db, row.get("provider_user_id"), horse.get("id")):
        raise HTTPException(409, "The provider no longer holds a grant for this horse; this visit prep is closed.")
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
    seen = item.get("recorded_at")
    if seen is not None and expected_recorded_at != seen:
        raise HTTPException(409, "This item was already recorded. Reload it and try again.")
    ts = _now()
    update: Dict[str, Any] = {"$set": {f"items.$.{field}": value, "items.$.note": (note or "").strip()[:500] or None,
                                       "items.$.recorded_by": uid, "items.$.recorded_at": ts}}
    if seen is not None:
        update["$push"] = {"items.$.history": {field: item.get(field), "note": item.get("note"),
                                               "recorded_by": item.get("recorded_by"), "recorded_at": seen}}
    result = await db[LISTS].update_one(
        {"id": list_id, "items": {"$elemMatch": {"key": key, "recorded_at": seen}}}, update)
    if result.matched_count != 1:
        raise HTTPException(409, "This item changed. Reload it and try again.")
    return view(await db[LISTS].find_one({"id": list_id}, {"_id": 0}))
