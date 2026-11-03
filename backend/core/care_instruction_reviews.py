"""Version-specific review of material care-instruction changes (FF-08-R005).

With ``CARE_INSTRUCTION_REVIEWS_ENABLED`` on, a material change to a horse's
staff-facing instructions asks each worker who carries out that horse's care
to review the new version, one need per worker per version (lead rulings of
3 Nov 2026):

- Material: any staff-executed care-profile field that changes, through the
  reasoned care-plan change or the care-profile edit (both call
  ``material_paths``, so the two cannot drift), and starting or ending stall
  rest. ``NOT_MATERIAL`` lists the descriptive fields that are not
  instructions; anything else, including a field added later, is material.
- Who: the assignee of each open task for the horse due in the next
  ``WINDOW_DAYS`` days, and the current staff holding a role such a task is
  assigned to; never the person who made the change. Someone assigned later
  is given the open need the next time it is read; someone no longer on
  those tasks before reviewing has their need closed as ``unassigned``, never
  as reviewed.
- One need per version: a newer change supersedes every open need for the
  horse, and a review names the version it read. Reviewing a version that is
  no longer current is refused (409 ``instruction_version_superseded``).
- Nothing else closes a need. A shift handoff review, a task completion, a
  missed-care or community-help acknowledgement never touch this table.
- In-app only. Each need sends its worker one inbox notice. A change its
  editor marks urgent also goes, in-app, to the barn admin and managers
  (``community_help.ESCALATION_ROLES``). No SMS (FD-53 is not active) and no
  response time is promised. A need is information: it never blocks a task
  (C65 asks the founder whether it should), and reviewing grants nothing.

Off, nothing here is written and the routes are not mounted.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

ENV = "CARE_INSTRUCTION_REVIEWS_ENABLED"
HEADS = "care_instruction_heads"
CHANGES = "care_instruction_changes"
REVIEWS = "care_instruction_reviews"
NOTICE_CATEGORY = "care_instruction_review"
WINDOW_DAYS = 7
OPEN_TASK_STATUSES = ("scheduled", "due", "overdue", "in_progress")
OPEN, REVIEWED, SUPERSEDED, UNASSIGNED = "open", "reviewed", "superseded", "unassigned"
SOURCES = ("care_plan_change", "care_profile_edit", "stall_rest_started", "stall_rest_ended")
# Descriptive care-profile fields that are not instructions anyone carries out.
NOT_MATERIAL: Mapping[str, frozenset] = {
    "riding_training": frozenset({"discipline", "current_level", "goals_short_term", "goals_long_term",
                                  "competition_goals"}),
}
MAX_HORSES_PER_READ = 100
_log = logging.getLogger(__name__)
_indexed: set = set()   # database names whose indexes this process has made


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _refuse(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


async def _ensure_indexes(db) -> None:
    name = getattr(db, "name", None)
    if name in _indexed:
        return
    await db[HEADS].create_index([("horse_id", 1)], unique=True, name="cih_horse_unique")
    await db[CHANGES].create_index([("horse_id", 1), ("version", 1)], unique=True, name="cic_horse_version_unique")
    await db[REVIEWS].create_index([("horse_id", 1), ("worker_id", 1), ("version", 1)], unique=True,
                                   name="cir_horse_worker_version_unique")
    await db[REVIEWS].create_index([("worker_id", 1), ("status", 1)], name="cir_worker_status")
    _indexed.add(name)


# ---------------- what is material ----------------

def material_paths(before: Optional[Mapping[str, Any]], after: Optional[Mapping[str, Any]],
                   sections: Iterable[str]) -> List[str]:
    """The ``section.field`` paths a care-profile write changed that someone carries out. The one test both
    profile writers use: a field resent with its old value, or a descriptive field, is not a change to review."""
    before, after = before or {}, after or {}
    out = []
    for section in sorted(set(sections)):
        old, new = before.get(section) or {}, after.get(section) or {}
        if not isinstance(old, Mapping) or not isinstance(new, Mapping):
            old, new = {"": old}, {"": new}
        skip = NOT_MATERIAL.get(section, frozenset())
        for key in sorted(set(old) | set(new), key=str):
            if not isinstance(key, str) or key.startswith("_") or key in skip:
                continue
            if old.get(key) != new.get(key):
                out.append(f"{section}.{key}" if key else section)
    return out


def profile_after(existing: Optional[Mapping[str, Any]], sets: Mapping[str, Any]) -> Dict[str, Any]:
    """The profile as a ``$set`` of whole sections (``section``) or fields (``section.field``) leaves it: computed
    from the profile the write was checked against, not re-read, so another writer's change is never counted."""
    after = {k: (dict(v) if isinstance(v, Mapping) else v) for k, v in (existing or {}).items()}
    for path, value in sets.items():
        section, _, field = path.partition(".")
        if field:
            body = after.get(section)
            after[section] = {**(body if isinstance(body, Mapping) else {}), field: value}
        else:
            after[section] = value
    return after


# ---------------- who must review ----------------

async def _role_holders(db, barn_id: str, roles: List[str]) -> List[str]:
    if not roles:
        return []
    from core.facility_maintenance import MEMBERSHIPS
    ids = [r["id"] for r in await db.users.find({"barn_id": barn_id, "role": {"$in": roles}},
                                                {"_id": 0, "id": 1}).to_list(500) if r.get("id")]
    async for m in db[MEMBERSHIPS].find(
            {"membership_status": "active", "account_type": "facility", "source": {"$ne": "users_mirror"},
             "role": {"$in": roles}, "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]},
            {"_id": 0, "user_id": 1}).limit(500):
        if isinstance(m.get("user_id"), str):
            ids.append(m["user_id"])
    return ids


async def affected_workers(db, horse: Mapping[str, Any], now: Optional[datetime] = None) -> List[str]:
    """Current staff of the horse's barn on its open tasks due within the window: each task's assignee, and the
    holders of a role a task is assigned to (checked through ``barn_principals``, so a suspended or departed
    person is never asked)."""
    from core.facility_maintenance import barn_principals
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    barn_id = horse["barn_id"]
    horizon = ((now or _now()) + timedelta(days=WINDOW_DAYS)).isoformat()
    tasks = await db.tasks.find(
        {"barn_id": barn_id, "linked_horse_ids": horse["id"], "status": {"$in": list(OPEN_TASK_STATUSES)},
         "scheduled_at": {"$lte": horizon}, "archived_at": {"$exists": False}},
        {"_id": 0, "assignee_user_id": 1, "assignee_role": 1}).to_list(500)
    people = [t["assignee_user_id"] for t in tasks if isinstance(t.get("assignee_user_id"), str)]
    roles = sorted({t["assignee_role"] for t in tasks
                    if isinstance(t.get("assignee_role"), str) and t["assignee_role"] in STAFF_ASSIGNMENT_TARGET_ROLES})
    holders = await _role_holders(db, barn_id, roles)
    current = await barn_principals(db, barn_id, people + holders)
    out = []
    for uid in dict.fromkeys(people + holders):
        person = current.get(uid)
        if not person or person.get("role") not in STAFF_ASSIGNMENT_TARGET_ROLES:
            continue
        if uid in holders and uid not in people and person.get("role") not in roles:
            continue   # listed through a role they no longer hold here
        out.append(uid)
    return out


# ---------------- notices: in-app only ----------------

async def _notify(db, *, key: str, event: str, horse: Mapping[str, Any], recipients: Iterable[str], title: str,
                  summary: str) -> int:
    """One inbox notice per recipient and key (a retry writes nothing new). Never raises: the change it describes
    already stands, and the need is listed whether or not its notice was delivered."""
    written = 0
    try:
        stamp = _now().isoformat()
        for uid in recipients:
            nid = "ntf_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{key}|{event}|{uid}").hex
            try:
                await db.notifications.insert_one({
                    "_id": nid, "id": nid, "user_id": uid, "event_id": key,
                    "event_type": f"{NOTICE_CATEGORY}.{event}", "category": NOTICE_CATEGORY,
                    "title": title[:200], "summary": summary[:200], "link": "/care/instruction-reviews",
                    "link_label": "Review the change", "task_id": None, "subject_horse_ids": [horse["id"]],
                    "occurred_at": stamp, "read_at": None, "created_at": stamp})
                written += 1
            except DuplicateKeyError:
                continue
    except Exception:  # noqa: BLE001 - logged; the need itself stands
        _log.exception("Instruction review notice %s for %s failed", event, key)
    return written


def _paths_label(paths: Iterable[str]) -> str:
    sections = sorted({p.split(".", 1)[0].replace("_", " ") for p in paths})
    return ", ".join(sections) or "care instructions"


# ---------------- versions and needs ----------------

def _need_id(horse_id: str, worker_id: str, version: int) -> str:
    return "cir_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{horse_id}|{worker_id}|{version}").hex


def _digest(change: Mapping[str, Any]) -> str:
    shown = {k: change.get(k) for k in ("horse_id", "version", "source", "source_id", "paths", "reason", "urgent")}
    return hashlib.sha256(json.dumps(shown, sort_keys=True, default=str).encode()).hexdigest()


async def _head(db, horse_id: str) -> int:
    row = await db[HEADS].find_one({"horse_id": horse_id}, {"_id": 0, "version": 1})
    return int((row or {}).get("version") or 0)


async def _current_change(db, horse_id: str) -> Optional[Dict[str, Any]]:
    version = await _head(db, horse_id)
    if not version:
        return None
    return await db[CHANGES].find_one({"horse_id": horse_id, "version": version}, {"_id": 0})


async def reconcile(db, horse: Mapping[str, Any], *, now: Optional[datetime] = None,
                    change: Optional[Mapping[str, Any]] = None) -> Dict[str, int]:
    """Bring the current version's needs in line with who works the horse now: open one for each affected worker
    who has none, reopen an ``unassigned`` one for a worker who is back, and close an open one as ``unassigned``
    for a worker no longer on the horse's tasks. A reviewed need is never changed. Each move is a compare-and-set
    on the status it read, so two readers at once cannot both apply it."""
    change = change or await _current_change(db, horse["id"])
    if not change:
        return {"opened": 0, "reopened": 0, "unassigned": 0}
    version, at = change["version"], (now or _now()).isoformat()
    workers = set(await affected_workers(db, horse, now)) - {change.get("created_by")}
    rows = {r["worker_id"]: r for r in await db[REVIEWS].find(
        {"horse_id": horse["id"], "version": version}, {"_id": 0}).to_list(None)}
    opened, reopened, closed, told = 0, 0, 0, []
    for uid in sorted(workers):
        row = rows.get(uid)
        if row is None:
            try:
                await db[REVIEWS].insert_one({
                    "id": _need_id(horse["id"], uid, version), "horse_id": horse["id"], "barn_id": horse["barn_id"],
                    "worker_id": uid, "version": version, "change_id": change["id"], "status": OPEN,
                    "urgent": bool(change.get("urgent")), "opened_at": at, "closed_at": None,
                    "reviewed_at": None, "review_digest": None, "superseded_by_version": None})
                opened += 1
                told.append(uid)
            except DuplicateKeyError:
                continue   # another reader opened it
        elif row["status"] == UNASSIGNED:
            done = await db[REVIEWS].update_one({"id": row["id"], "status": UNASSIGNED},
                                                {"$set": {"status": OPEN, "closed_at": None, "reopened_at": at}})
            reopened += done.modified_count
    for uid, row in rows.items():
        if uid not in workers and row["status"] == OPEN:
            done = await db[REVIEWS].update_one({"id": row["id"], "status": OPEN, "version": version},
                                                {"$set": {"status": UNASSIGNED, "closed_at": at}})
            closed += done.modified_count
    if told:
        verb = "Urgent: care instructions changed" if change.get("urgent") else "Care instructions changed"
        await _notify(db, key=change["id"], event="review_needed", horse=horse, recipients=told,
                      title=f"{verb} for {horse.get('name') or 'a horse'}",
                      summary=f"Review the new version ({_paths_label(change.get('paths') or [])}).")
    return {"opened": opened, "reopened": reopened, "unassigned": closed}


async def record_change(db, *, horse: Mapping[str, Any], actor: Mapping[str, Any], source: str,
                        source_id: Optional[str], paths: List[str], reason: Optional[str] = None,
                        urgent: bool = False, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """A material change has been written: take the next version for the horse, record what changed, supersede
    every open need for an earlier version, and open the new version's needs. None when nothing material changed.
    Versions come from one counter per horse, so two writers never share a number."""
    if source not in SOURCES:
        raise ValueError(f"unknown instruction review source {source!r}")
    if not paths:
        return None
    await _ensure_indexes(db)
    now = now or _now()
    head = await db[HEADS].find_one_and_update(
        {"horse_id": horse["id"]}, {"$inc": {"version": 1}, "$setOnInsert": {"barn_id": horse["barn_id"]}},
        upsert=True, return_document=ReturnDocument.AFTER, projection={"_id": 0, "version": 1})
    version = int(head["version"])
    change = {
        "id": "cic_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{horse['id']}|{version}").hex,
        "horse_id": horse["id"], "barn_id": horse["barn_id"], "version": version, "source": source,
        "source_id": source_id, "paths": sorted(paths), "reason": (reason or "")[:1000] or None,
        "urgent": bool(urgent), "created_by": actor.get("id"), "created_by_name": actor.get("full_name"),
        "created_at": now.isoformat(),
    }
    await db[CHANGES].insert_one(dict(change))
    superseded = await db[REVIEWS].update_many(
        {"horse_id": horse["id"], "status": OPEN, "version": {"$lt": version}},
        {"$set": {"status": SUPERSEDED, "superseded_by_version": version, "closed_at": now.isoformat()}})
    counts = await reconcile(db, horse, now=now, change=change)
    escalated = 0
    if change["urgent"]:
        from core.community_help import ESCALATION_ROLES, barn_staff_ids
        managers = [u for u in await barn_staff_ids(db, horse["barn_id"], ESCALATION_ROLES) if u != actor.get("id")]
        escalated = await _notify(db, key=change["id"], event="urgent_change", horse=horse, recipients=managers,
                                  title=f"Urgent care instruction change for {horse.get('name') or 'a horse'}",
                                  summary=f"{_paths_label(paths)}: {(reason or 'no reason given')[:150]}")
    return {"version": version, "change_id": change["id"], "superseded": superseded.modified_count,
            "escalated": escalated, **counts}


async def after_write(db, **kwargs) -> Optional[Dict[str, Any]]:
    """``record_change`` for a writer whose own change has already landed. A failure here is logged and reported
    on the writer's response (``recorded: False``) instead of failing a change that stands."""
    if not enabled():
        return None
    try:
        out = await record_change(db, **kwargs)
        return None if out is None else {"recorded": True, **out}
    except Exception:  # noqa: BLE001 - the change stands; the gap is logged and returned
        _log.exception("Instruction review for horse %s (%s) was not recorded",
                       (kwargs.get("horse") or {}).get("id"), kwargs.get("source"))
        return {"recorded": False}


# ---------------- reads and the review ----------------

async def _horse(db, barn_id: str, horse_id: str) -> Dict[str, Any]:
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0, "id": 1, "barn_id": 1, "name": 1})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


def _require_staff(user: Mapping[str, Any]) -> None:
    from core import barn_scope
    barn_scope.require_barn_staff(dict(user))


def _change_view(change: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if not change:
        return None
    return {k: change.get(k) for k in ("id", "version", "source", "paths", "reason", "urgent", "created_by_name",
                                       "created_at")}


async def _my_horse_ids(db, user: Mapping[str, Any], barn_id: str, now: datetime) -> List[str]:
    from core.facility_maintenance import barn_principal
    me = await barn_principal(db, barn_id, user.get("id"))
    horizon = (now + timedelta(days=WINDOW_DAYS)).isoformat()
    who = [{"assignee_user_id": user.get("id")}]
    if me and me.get("role"):
        who.append({"assignee_role": me["role"]})
    ids: List[str] = []
    async for t in db.tasks.find(
            {"barn_id": barn_id, "status": {"$in": list(OPEN_TASK_STATUSES)}, "scheduled_at": {"$lte": horizon},
             "archived_at": {"$exists": False}, "$or": who}, {"_id": 0, "linked_horse_ids": 1}).limit(1000):
        ids.extend(h for h in t.get("linked_horse_ids") or [] if isinstance(h, str))
    async for r in db[REVIEWS].find({"worker_id": user.get("id"), "barn_id": barn_id, "status": OPEN},
                                    {"_id": 0, "horse_id": 1}).limit(MAX_HORSES_PER_READ):
        ids.append(r["horse_id"])
    return list(dict.fromkeys(ids))[:MAX_HORSES_PER_READ]


async def mine(db, user: Mapping[str, Any], barn_id: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The worker's open needs, after bringing each horse they work up to date (so a task assigned since the change
    shows its need now)."""
    _require_staff(user)
    await _ensure_indexes(db)
    now = now or _now()
    horse_ids = await _my_horse_ids(db, user, barn_id, now)
    horses = {h["id"]: h for h in await db.horses.find({"id": {"$in": horse_ids}, "barn_id": barn_id},
                                                        {"_id": 0, "id": 1, "barn_id": 1, "name": 1}).to_list(None)}
    for hid in horse_ids:
        if hid in horses and await _head(db, hid):
            await reconcile(db, horses[hid], now=now)
    rows = await db[REVIEWS].find({"worker_id": user.get("id"), "barn_id": barn_id, "status": OPEN},
                                  {"_id": 0}).sort("opened_at", 1).to_list(200)
    changes = {c["id"]: c for c in await db[CHANGES].find(
        {"id": {"$in": [r["change_id"] for r in rows]}}, {"_id": 0}).to_list(None)}
    return {"items": [{"horse_id": r["horse_id"], "horse_name": (horses.get(r["horse_id"]) or {}).get("name"),
                       "version": r["version"], "urgent": r.get("urgent", False), "opened_at": r["opened_at"],
                       "change": _change_view(changes.get(r["change_id"]))} for r in rows]}


async def review(db, user: Mapping[str, Any], barn_id: str, horse_id: str, version: Any,
                 now: Optional[datetime] = None) -> Dict[str, Any]:
    """The worker has read this version. Only an open need for the current version can be reviewed; the review
    keeps a digest of the change it covered."""
    _require_staff(user)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise _refuse(422, "instruction_version_invalid", "Say which version you reviewed.")
    horse = await _horse(db, barn_id, horse_id)
    now = now or _now()
    head = await _head(db, horse_id)
    if version != head:
        raise _refuse(409, "instruction_version_superseded",
                      "These instructions have changed again. Review the current version.", current_version=head)
    change = await db[CHANGES].find_one({"horse_id": horse_id, "version": version}, {"_id": 0})
    need = {"horse_id": horse_id, "worker_id": user.get("id"), "version": version}
    row = await db[REVIEWS].find_one(need, {"_id": 0})
    if row is None or row["status"] == UNASSIGNED:
        await reconcile(db, horse, now=now, change=change)   # assigned since the last read
        row = await db[REVIEWS].find_one(need, {"_id": 0})
    if row is None or row["status"] == UNASSIGNED:
        raise _refuse(404, "instruction_review_not_needed", "There is no review waiting for you on this horse.")
    if row["status"] == REVIEWED:
        return {"replayed": True, "review": row}
    done = await db[REVIEWS].find_one_and_update(
        {**need, "status": OPEN},
        {"$set": {"status": REVIEWED, "reviewed_at": now.isoformat(), "closed_at": now.isoformat(),
                  "review_digest": _digest(change or {})}},
        return_document=ReturnDocument.AFTER, projection={"_id": 0})
    if done is None:
        latest = await db[REVIEWS].find_one(need, {"_id": 0}) or {}
        if latest.get("status") == REVIEWED:
            return {"replayed": True, "review": latest}
        raise _refuse(409, "instruction_version_superseded",
                      "These instructions have changed again. Review the current version.",
                      current_version=await _head(db, horse_id))
    return {"replayed": False, "review": done}


async def horse_status(db, user: Mapping[str, Any], barn_id: str, horse_id: str,
                       now: Optional[datetime] = None) -> Dict[str, Any]:
    """Barn management or a trainer: the current version, each worker's need for it, and recent changes."""
    from core import barn_scope
    from core.facility_maintenance import barn_principals
    barn_scope.require_barn_lead(dict(user))
    horse = await _horse(db, barn_id, horse_id)
    await _ensure_indexes(db)
    change = await _current_change(db, horse_id)
    if change:
        await reconcile(db, horse, now=now, change=change)
    needs = await db[REVIEWS].find({"horse_id": horse_id, "version": (change or {}).get("version", 0)},
                                   {"_id": 0}).to_list(None)
    names = await barn_principals(db, barn_id, [n["worker_id"] for n in needs])
    history = await db[CHANGES].find({"horse_id": horse_id}, {"_id": 0}).sort("version", -1).to_list(20)
    return {"horse_id": horse_id, "horse_name": horse.get("name"), "current": _change_view(change),
            "needs": [{"worker_id": n["worker_id"], "worker_name": (names.get(n["worker_id"]) or {}).get("name"),
                       "status": n["status"], "opened_at": n["opened_at"], "reviewed_at": n.get("reviewed_at"),
                       "closed_at": n.get("closed_at")} for n in sorted(needs, key=lambda n: n["opened_at"])],
            "history": [_change_view(c) for c in history]}
