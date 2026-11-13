"""Stall rest and rehab steps use the current authored limits and actual observations (FF-10-R007, slice 2).

With ``CARE_REHAB_LIMITS_ENABLED`` on (lead rulings of 3 Nov 2026):

* A stall-rest order's restrictions are versioned. ``revise_restrictions`` writes a new version (a compare-and-set on
  the version read; who, when and why kept in its history; the horse's copy follows) and is a material instruction
  change, so the horse's workers are asked to review it where reviews are on (FF-08-R005).
* A rehab task may carry limits ``payload.limits`` = {activity, minutes, surface, notes}, authored only by someone with
  ``stall_rest:manage`` (on the task or its template).
* Reading a rehab or turnout task on a horse on stall rest shows the order's current restrictions and version, read
  at that moment, never a copy kept on the task (``decorate``).
* Completing a rehab task records what was observed (``payload_actual.observed``) beside the limits in force and the
  version the worker was shown (``payload_actual.limits_version``). An observation over the limits, or one made against
  an older version, is flagged, never refused (it records what already happened): a review item for barn management
  (``care_rehab_flags``), told in the app. Nothing here clears a restriction or certifies fitness.
* While an order is in place, the horse's status is the order's: the general horse edit refuses to change it
  (409 ``stall_rest_active``) and points to the end-stall-rest route, which needs stall_rest:manage and records who
  ended it.

Off, nothing here runs: tasks, the horse edit and completions behave as before.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_REHAB_LIMITS_ENABLED"
FLAGS = "care_rehab_flags"
NOTICE_CATEGORY = "care_rehab_flag"
LIMIT_TASK_CATEGORIES = ("rehab", "turnout_out", "turnout_in")   # shown the order's restrictions
CHECKED_CATEGORIES = ("rehab",)                                   # observations checked against the limits
LIMIT_KEYS = ("activity", "minutes", "surface", "notes")
OBSERVED_KEYS = ("minutes", "surface", "notes")
AUTHOR_KEY = "limits_set_by"   # who set a rehab task's limits, with this lane on
_log = logging.getLogger(__name__)


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def version_of(order: Optional[Mapping[str, Any]]) -> int:
    """An order made before versions existed is version 1."""
    return int((order or {}).get("restrictions_version") or 1)


# ---------------- the order's restrictions, versioned ----------------

async def revise_restrictions(db, horse: Mapping[str, Any], user: Mapping[str, Any], body: Mapping[str, Any]) -> Dict[str, Any]:
    from core import care_lifecycle as cl
    from core.horse_scope import refuse_merged   # FF-06-R005: a new version of the restrictions is a new fact
    await refuse_merged(db, dict(user), dict(horse))
    order = await cl.current_stall_rest(db, horse["id"])
    if not order:
        raise HTTPException(409, {"code": "stall_rest_not_active", "message": "This horse is not on stall rest."})
    reason = body.get("reason").strip() if isinstance(body.get("reason"), str) else ""
    if not reason:
        raise HTTPException(422, "Say why the restrictions change.")
    turnout = body.get("turnout")
    if turnout not in cl.STALL_REST_TURNOUT:
        raise HTTPException(422, "Turnout under stall rest is none, hand_walk or small_paddock.")
    minutes = body.get("hand_walk_minutes")
    if turnout == "hand_walk" and not (isinstance(minutes, int) and not isinstance(minutes, bool) and minutes > 0):
        raise HTTPException(422, "Hand walking needs the minutes per day.")
    if turnout != "hand_walk":
        minutes = None
    notes = body.get("notes") if isinstance(body.get("notes"), str) else ""
    expected = body.get("expected_version")
    current = version_of(order)
    # The order read: an order that ended, with a new one started at the same version, is not the one read.
    if "order_id" in body and body.get("order_id") != order["id"]:
        raise HTTPException(409, {"code": "restrictions_changed", "current_version": current,
                                  "message": "This horse's stall-rest order changed since you read it. Reload it."})
    if expected != current:
        raise HTTPException(409, {"code": "restrictions_changed", "current_version": current,
                                  "message": "These restrictions changed since you read them. Reload them."})
    restrictions = {"turnout": turnout, "hand_walk_minutes": minutes, "notes": notes[:1000]}
    if restrictions == order.get("restrictions"):
        raise HTTPException(422, "Those are the restrictions already in place.")
    at, version = _now(), current + 1
    entry = {"version": current, "restrictions": order.get("restrictions"), "replaced_at": at,
             "replaced_by_user_id": user.get("id"), "replaced_by_name": user.get("full_name"), "reason": reason[:500]}
    version_query = {"restrictions_version": current} if order.get("restrictions_version") else {
        "restrictions_version": {"$exists": False}}
    done = await db.stall_rest_orders.update_one(
        {"id": order["id"], "ended_at": None, **version_query},
        {"$set": {"restrictions": restrictions, "restrictions_version": version, "restrictions_updated_at": at},
         "$push": {"restrictions_history": entry}})
    if not done.matched_count:
        raise HTTPException(409, {"code": "restrictions_changed", "message": "These restrictions changed since you read them. Reload them."})
    # The horse's copy follows, never back to an older version a slower reviser wrote.
    await db.horses.update_one({"id": horse["id"], "barn_id": horse["barn_id"], "stall_rest.order_id": order["id"],
                                "stall_rest.restrictions_version": {"$not": {"$gte": version}}},
                               {"$set": {"stall_rest.restrictions": restrictions, "stall_rest.restrictions_version": version}})
    from core import care_instruction_reviews as cir   # FF-08-R005: a revised restriction is a material change
    review = await cir.after_write(db, horse=dict(horse), actor=dict(user), source="stall_rest_restrictions",
                                   source_id=order["id"], paths=["stall_rest.restrictions"], reason=reason)
    out = {**order, "restrictions": restrictions, "restrictions_version": version}
    out.pop("restrictions_history", None)
    return {"order": out, "instruction_review": review}


# ---------------- rehab limits on tasks and templates ----------------

def clean_limits(limits: Any) -> Optional[Dict[str, Any]]:
    if limits in (None, {}):
        return None
    if not isinstance(limits, Mapping) or set(limits) - set(LIMIT_KEYS):
        raise HTTPException(422, f"Rehab limits are {', '.join(LIMIT_KEYS)}.")
    out: Dict[str, Any] = {}
    minutes = limits.get("minutes")
    if minutes is not None:
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 < minutes <= 600:
            raise HTTPException(422, "Rehab limit minutes are a whole number from 1 to 600.")
        out["minutes"] = minutes
    for key in ("activity", "surface", "notes"):
        value = limits.get(key)
        if value is not None:
            if not isinstance(value, str) or len(value) > 500:
                raise HTTPException(422, f"Rehab limit {key} is a short text.")
            if value.strip():
                out[key] = value.strip()
    return out or None


def check_authored_limits(user: Mapping[str, Any], category: Optional[str], payload: Any,
                          previous: Any = None) -> Any:
    """For a task or template write: rehab limits are written only by someone with stall_rest:manage, and only in
    their shape. Returns the payload with its limits cleaned. A payload that leaves out ``limits`` keeps the ones
    already there. Off, it is returned as is, less any author stamp: only this lane, on, ever writes one, so limits
    stored while it was off are never taken for authored ones."""
    if not isinstance(payload, Mapping):
        return payload
    if not enabled():
        return {k: v for k, v in payload.items() if k != AUTHOR_KEY} if AUTHOR_KEY in payload else payload
    prior = previous if isinstance(previous, Mapping) else {}
    before, by = prior.get("limits"), prior.get(AUTHOR_KEY)
    if "limits" not in payload:
        payload = {**payload, "limits": before}   # left out: the ones already there stay
    else:
        payload = {**payload, "limits": clean_limits(payload.get("limits"))}
    limits = payload["limits"]
    if limits == before:   # unchanged: anyone who may edit the task keeps it as it is, author and all
        out = {k: v for k, v in payload.items() if k not in ("limits", AUTHOR_KEY)}
        if limits and category == "rehab":
            out.update({"limits": limits, **({AUTHOR_KEY: by} if by else {})})
        return out   # a task or template no longer rehab carries no rehab limits
    if limits and category != "rehab":
        raise HTTPException(422, "Only a rehab task carries rehab limits.")
    from core.permissions import has_capability
    if not has_capability(dict(user), "stall_rest:manage"):
        raise HTTPException(403, {"code": "rehab_limits_authority",
                                  "message": "Rehab limits are set by whoever manages stall rest for the barn."})
    out = {k: v for k, v in payload.items() if k not in ("limits", AUTHOR_KEY)}
    if limits:
        out.update({"limits": limits, AUTHOR_KEY: {"user_id": user.get("id"), "name": user.get("full_name"),
                                                   "at": _now()}})
    return out


def authored_limits(task: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """A rehab task's own limits, only when someone who manages stall rest set them with this lane on: limits stored
    while it was off, by anyone, or in another shape, are not trusted (and are not shown as the limits)."""
    payload = task.get("payload") if isinstance(task.get("payload"), Mapping) else {}
    if task.get("category") != "rehab" or not isinstance(payload.get(AUTHOR_KEY), Mapping):
        return None
    try:
        return clean_limits(payload.get("limits"))
    except HTTPException:
        return None


# ---------------- what a task shows: the current limits, read now ----------------

async def decorate(db, user: Mapping[str, Any], barn_id: str, tasks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Attach ``current_limits`` to each rehab or turnout task: the horse's current stall-rest restrictions and their
    version (read now), and a rehab task's own limits. Never a horse whose owner removed the reader (FD-27)."""
    if not enabled():
        return tasks
    from core.horse_scope import fenced_horse_ids
    fenced = set(await fenced_horse_ids(db, dict(user), barn_id))   # the barn being read
    horse_ids = sorted({h for t in tasks if t.get("category") in LIMIT_TASK_CATEGORIES
                        for h in (t.get("linked_horse_ids") or []) if isinstance(h, str) and h not in fenced})
    orders: Dict[str, Dict[str, Any]] = {}
    if horse_ids:
        async for o in db.stall_rest_orders.find({"horse_id": {"$in": horse_ids}, "barn_id": barn_id, "ended_at": None},
                                                 {"_id": 0, "id": 1, "horse_id": 1, "restrictions": 1,
                                                  "restrictions_version": 1}):
            orders[o["horse_id"]] = o
    for t in tasks:
        if t.get("category") not in LIMIT_TASK_CATEGORIES:
            continue
        stall_rest = [{"horse_id": h, "order_id": orders[h]["id"], "version": version_of(orders[h]),
                       "restrictions": orders[h].get("restrictions")}
                      for h in (t.get("linked_horse_ids") or []) if h in orders]
        own = authored_limits(t)
        if stall_rest or own:
            t["current_limits"] = {"stall_rest": stall_rest, "task": own or None}
    return tasks


# ---------------- what a completion records: the observation against the limits ----------------

def _over(observed: Mapping[str, Any], own: Optional[Mapping[str, Any]], orders: List[Mapping[str, Any]]) -> List[str]:
    reasons: List[str] = []
    minutes = observed.get("minutes")
    if isinstance(minutes, (int, float)) and not isinstance(minutes, bool):
        if own and isinstance(own.get("minutes"), int) and minutes > own["minutes"]:
            reasons.append("minutes_over_task_limit")
        for o in orders:
            r = o.get("restrictions") or {}
            if r.get("turnout") == "hand_walk" and isinstance(r.get("hand_walk_minutes"), int) and minutes > r["hand_walk_minutes"]:
                reasons.append("minutes_over_stall_rest_limit")
    surface = observed.get("surface")
    if own and own.get("surface") and isinstance(surface, str) and surface.strip() and \
            surface.strip().lower() != own["surface"].lower():
        reasons.append("surface_differs")
    return sorted(set(reasons))


def _minutes(value: Any) -> Optional[float]:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def _observed(actual: Mapping[str, Any]) -> Dict[str, Any]:
    raw = actual.get("observed") if isinstance(actual.get("observed"), Mapping) else {}
    return {k: raw.get(k) for k in OBSERVED_KEYS if raw.get(k) not in (None, "")}


def _stale(shown: Any, orders: List[Mapping[str, Any]]) -> bool:
    """``limits_version`` is the version shown: one number (a single horse's order) or, for a task on several horses,
    ``{order_id: version}``. An order the worker was not shown a version of is not judged stale."""
    if isinstance(shown, Mapping):
        return any(isinstance(shown.get(o["id"]), int) and shown[o["id"]] < version_of(o) for o in orders)
    return isinstance(shown, int) and not isinstance(shown, bool) and any(shown < version_of(o) for o in orders)


async def after_completion(db, task: Mapping[str, Any], completion: Mapping[str, Any], user: Mapping[str, Any],
                           *, closing: bool = True) -> Optional[Dict[str, Any]]:
    """Record each rehab record's observation against the limits in force and the version shown, its minutes added to
    the step's earlier partial records (a partial is checked when recorded, so a step left open, or closed as skipped,
    refused or by a correction, is still judged). An over-limit or out-of-date record is flagged for barn management:
    one open review item per step, each later record's reasons added to it. Never raises: the completion stands."""
    if not enabled() or task.get("category") not in CHECKED_CATEGORIES:
        return None
    flag, created, check = None, False, None
    try:
        actual = completion.get("payload_actual") if isinstance(completion.get("payload_actual"), Mapping) else {}
        not_done = completion.get("outcome") in ("skipped", "refused")
        observed = {} if not_done else _observed(actual)   # a step not done observed nothing itself
        own = authored_limits(task)
        horse_ids = [h for h in (task.get("linked_horse_ids") or []) if isinstance(h, str)]
        orders = await db.stall_rest_orders.find({"horse_id": {"$in": horse_ids}, "barn_id": task.get("barn_id"),
                                                  "ended_at": None}, {"_id": 0}).to_list(20)
        if not own and not orders:
            return None
        from core.care_task_outcomes import PROGRESS_FIELD
        partials = await db.task_completions.find(
            {"task_id": task.get("id"), "barn_id": task.get("barn_id"), PROGRESS_FIELD: True,
             "voided": {"$ne": True}, "id": {"$ne": completion["id"]}}, {"_id": 0, "payload_actual": 1}).to_list(50)
        parts = [_minutes(observed.get("minutes"))] + [
            _minutes(_observed(p.get("payload_actual") or {}).get("minutes")) for p in partials]
        total = sum(m for m in parts if m is not None) if any(m is not None for m in parts) else None
        if not_done and total is None:
            return None   # skipped or refused with nothing recorded before: nothing to check
        shown = None if not_done else actual.get("limits_version")
        reasons = _over({**observed, "minutes": total}, own, orders)
        if _stale(shown, orders):
            reasons.append("limits_changed_since_shown")
        # What this record itself shows: its own minutes, surface or version. A record that adds nothing (skipped,
        # refused, or no minutes of its own) only joins an open item; the partials before it were judged as recorded.
        adds = bool(_stale(shown, orders) or _over(observed, own, orders) or
                    (_minutes(observed.get("minutes")) or 0) > 0)
        check = {"limits": own, "stall_rest": [{"order_id": o["id"], "version": version_of(o),
                                                "restrictions": o.get("restrictions")} for o in orders],
                 "shown_version": shown if isinstance(shown, (int, Mapping)) and not isinstance(shown, bool) else None,
                 "observed": observed, "total_minutes": total, "partial_records": len(partials),
                 "closing": closing, "over": sorted(set(reasons))}
        if check["over"]:
            # The review item first: a check that says "over" always has its item. One open item per step.
            try:
                await _ensure_flag_index(db)
            except Exception:  # noqa: BLE001 - without the index a race may open two items; the check still stands
                _log.exception("Rehab review item index could not be made")
            stamp = _now()
            step = {"task_id": task.get("id"), "barn_id": task.get("barn_id")}

            async def join_open():
                return await db[FLAGS].find_one_and_update(
                    {**step, "status": "open"},
                    {"$addToSet": {"reasons": {"$each": check["over"]}, "completion_ids": completion["id"]},
                     "$set": {"check": check, "updated_at": stamp}},
                    projection={"_id": 0}, return_document=True)
            flag = await join_open()
            # A record that adds nothing never opens an item: whatever it would show, the partials before it showed
            # when they were recorded (a partial whose own check failed is logged there), and the limits may have
            # changed since, so it names nobody.
            if flag is None and adds:
                flag = {"id": "crf_" + uuid.uuid5(uuid.NAMESPACE_URL, f"rehab|{completion['id']}").hex,
                        "barn_id": task.get("barn_id"), "horse_ids": horse_ids,
                        "task_id": task.get("id"), "task_title": task.get("title"), "completion_id": completion["id"],
                        "completion_ids": [completion["id"]],
                        "recorded_by_user_id": user.get("id"), "recorded_by_name": user.get("full_name"),
                        "reasons": check["over"], "check": check, "status": "open", "created_at": stamp,
                        "updated_at": stamp, "resolved_at": None, "resolved_by_user_id": None,
                        "resolution_note": None}
                from pymongo.errors import DuplicateKeyError
                try:
                    done = await db[FLAGS].update_one({"id": flag["id"]}, {"$setOnInsert": dict(flag)}, upsert=True)
                    created = bool(done.upserted_id)
                except DuplicateKeyError:   # another record of this step opened its item first: join it
                    flag = await join_open()
        await db.task_completions.update_one({"id": completion["id"]}, {"$set": {"limits_check": check}})
    except Exception:  # noqa: BLE001 - the completion stands; the missing check is logged
        _log.exception("Rehab limits check for task %s failed", task.get("id"))
        check = None
    if created:   # told once per review item, even if writing the check onto the completion failed
        try:
            await _tell_management(db, flag)
        except Exception:  # noqa: BLE001 - the item stands for management to find; the notice is logged
            _log.exception("Rehab limits notice for %s failed", flag["id"])
    return check


_flag_indexed: set = set()


async def _ensure_flag_index(db) -> None:
    """One open review item per step, enforced (two records of a step saved at once cannot open two)."""
    if db.name in _flag_indexed:
        return
    await db[FLAGS].create_index([("barn_id", 1), ("task_id", 1)], unique=True, name="crf_one_open_per_step",
                                 partialFilterExpression={"status": "open"})
    _flag_indexed.add(db.name)


async def _tell_management(db, flag: Mapping[str, Any]) -> None:
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    from core import care_instruction_reviews as cir
    from core.horse_ledger_grants import FENCE_FIELDS, REMOVED_FIELD, is_removed_custodian
    removed = {u for h in await db.horses.find({"id": {"$in": list(flag.get("horse_ids") or [])}},
                                               {"_id": 0, **FENCE_FIELDS}).to_list(20)
               for u in (h.get(REMOVED_FIELD) or []) if is_removed_custodian({"id": u}, h)}
    managers = [u for u in await cir._role_holders(db, flag["barn_id"], sorted(BARN_MANAGEMENT_ROLES))
                if u != flag.get("recorded_by_user_id") and u not in removed]
    stamp = _now()
    for uid in managers:
        nid = "ntf_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{flag['id']}|{uid}").hex
        try:
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, {
                "_id": nid, "id": nid, "user_id": uid, "event_id": flag["id"], "barn_id": flag["barn_id"],
                "event_type": f"{NOTICE_CATEGORY}.opened", "category": NOTICE_CATEGORY,
                "title": f"Rehab step over its limits: {flag.get('task_title') or 'a rehab task'}"[:200],
                "summary": f"{flag.get('recorded_by_name') or 'Staff'} recorded more than the limits allow. Review it."[:200],
                "link": "/today", "link_label": "Review it", "task_id": flag.get("task_id"),
                "subject_horse_ids": list(flag.get("horse_ids") or []), "occurred_at": stamp, "read_at": None,
                "created_at": stamp})
        except Exception:  # noqa: BLE001 - one notice failing never blocks the others
            continue


# ---------------- the review items ----------------

def _require_lead(user: Mapping[str, Any]) -> None:
    from core import barn_scope
    barn_scope.require_barn_lead(dict(user))


async def list_flags(db, user: Mapping[str, Any], barn_id: str, horse_id: Optional[str] = None,
                     include_resolved: bool = False) -> Dict[str, Any]:
    _require_lead(user)
    from core.horse_scope import fenced_horse_ids
    q: Dict[str, Any] = {"barn_id": barn_id}
    fenced = await fenced_horse_ids(db, user)   # FD-27: never a horse whose owner removed the reader
    if fenced:
        q["horse_ids"] = {"$nin": fenced}
    if horse_id:
        q["horse_ids"] = {"$nin": fenced, "$in": [horse_id]} if fenced else horse_id
    if not include_resolved:
        q["status"] = "open"
    rows = await db[FLAGS].find(q, {"_id": 0}).sort("created_at", -1).to_list(200)
    return {"items": rows}


async def resolve_flag(db, user: Mapping[str, Any], barn_id: str, flag_id: str, body: Mapping[str, Any]) -> Dict[str, Any]:
    _require_lead(user)
    from core.horse_scope import fenced_horse_ids
    note = body.get("note").strip() if isinstance(body.get("note"), str) else ""
    if not note:
        raise HTTPException(422, "Say what was done about it.")
    fenced = await fenced_horse_ids(db, user)
    scope: Dict[str, Any] = {"id": flag_id, "barn_id": barn_id, **({"horse_ids": {"$nin": fenced}} if fenced else {})}
    done = await db[FLAGS].find_one_and_update(
        {**scope, "status": "open"},
        {"$set": {"status": "resolved", "resolved_at": _now(), "resolved_by_user_id": user.get("id"),
                  "resolved_by_name": user.get("full_name"), "resolution_note": note[:1000]}},
        projection={"_id": 0}, return_document=True)
    if done is None:
        row = await db[FLAGS].find_one(scope, {"_id": 0})
        if not row:
            raise HTTPException(404, "Review item not found")
        raise HTTPException(409, {"code": "flag_resolved", "message": "This review item is already resolved."})
    return done


# ---------------- the horse's status while an order is in place ----------------

async def guard_status_change(db, horse: Mapping[str, Any], updates: Mapping[str, Any]) -> None:
    """The general horse edit never changes the status of a horse on stall rest: ending stall rest is its own act."""
    if not enabled() or "status" not in updates or updates.get("status") == horse.get("status"):
        return
    from core import care_lifecycle as cl
    if await cl.current_stall_rest(db, horse["id"]):
        raise HTTPException(409, {"code": "stall_rest_active", "end_route": f"/api/horses/{horse['id']}/stall-rest/end",
                                  "message": "This horse is on stall rest. End stall rest from its stall-rest panel "
                                             "(barn management or a trainer who manages stall rest) to change its status."})
