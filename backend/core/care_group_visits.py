"""Grouped provider visits organised by the barn (FF-10-R004..R006), on top of Providers' visits.

Care's organiser layer: barn management gathers a roster of horses for one provider visit, the horse's owner side
signs its own horse up, and management sends the checked horses to the provider as one visit request. Care writes
only ``care_group_visits``; everything about the visit itself stays Providers' (shared-writer contract with
Providers, 1 Nov 2026: care-group-visits-contract-for-providers-2026-11-01.md in the build notes):

* Sending calls ``core.provider_visit_requests.create`` as the organiser (barn management), so Providers' own checks
  run: a provider grant on every horse, one barn, future timing, a reply date within 30 days, at most 30 horses.
  Each send is one request under the operation id ``cgv-<group visit id>-v<n>``, tagged
  ``source={"kind": "care_group_visit", "id": ...}``; a retry of the same version returns the same request.
* A roster or timing change while the request is open is held until management sends again, which withdraws the
  open request (``provider_visit_requests.withdraw``) and sends version n+1; both are recorded. Once the provider
  has planned the visit, changes are the provider's alone: Care never writes the visit.
* The outcome is read through ``provider_visit_requests.get`` as the manager acting now (its ``visit_id`` once
  accepted), and the visit's timing through ``provider_visits.for_horse``. Care keeps the visit link on its own row.
* A group whose checked horses are all the acting manager's own is refused: Providers would file it as that
  manager's own request (``provider_visit_requests.is_owner_request``), which a group visit is not.
* A late sign-up (after the sign-up deadline) is shown and stays unchecked until management reviews it. Nothing is
  charged, booked or included on its own.

Behind ``CARE_GROUP_VISITS_ENABLED``; sending also needs Providers' visit requests switched on.
"""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_GROUP_VISITS_ENABLED"
COLLECTION = "care_group_visits"
DRAFT, SENT, CANCELLED = "draft", "sent", "cancelled"
MAX_HORSES = 30   # provider_visit_requests / provider_visits.MAX_HORSES
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{6,100}$")
EDITABLE = ("provider_user_id", "category", "service", "timing", "location", "signup_deadline", "note")


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _bad(message: str, status: int = 422, code: str = "group_visit_invalid") -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _text(value: Any, field: str, limit: int, *, required: bool = False) -> Optional[str]:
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


def _instant(value: Any, field: str) -> Optional[str]:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise _bad(f"{field} must be a date and time with an offset.")
    if parsed.tzinfo is None:
        raise _bad(f"{field} must be a date and time with an offset.")
    return parsed.astimezone(timezone.utc).isoformat()


def _is_management(user: Dict[str, Any], barn_id: str) -> bool:
    from core import barn_scope  # read when used: harnesses stub core modules
    return barn_scope.is_barn_management(user) and bool(barn_id)


def _require_management(user: Dict[str, Any], barn_id: str) -> None:
    if not _is_management(user, barn_id):
        raise HTTPException(403, "Only the barn's management organises a group visit.")


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("id", unique=True, name="cgv_id_unique")
    await db[COLLECTION].create_index([("barn_id", 1), ("status", 1)], name="cgv_barn_status")
    await db[COLLECTION].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, sparse=True,
                                      name="cgv_barn_create_request")


def _fields(body: Dict[str, Any], *, partial: bool) -> Dict[str, Any]:
    from core import provider_visits as pv
    out: Dict[str, Any] = {}
    unknown = sorted(set(body) - set(EDITABLE))
    if unknown:
        raise _bad(f"Not a group visit field: {', '.join(unknown)}.")
    if not partial or "provider_user_id" in body:
        out["provider_user_id"] = _text(body.get("provider_user_id"), "provider_user_id", 120, required=True)
    if not partial or "category" in body:
        if body.get("category") not in pv.CATEGORIES:
            raise _bad(f"category must be one of: {', '.join(pv.CATEGORIES)}.")
        out["category"] = body["category"]
    if not partial or "service" in body:
        out["service"] = _text(body.get("service"), "service", 200, required=True)
    if not partial or "timing" in body:
        try:   # Providers' timing shapes only: an exact time, a window or a day, stored as given
            out["timing"] = pv.normalize_timing(body.get("timing"))
        except HTTPException as exc:
            raise _bad(str(exc.detail))
    if "location" in body or not partial:
        out["location"] = _text(body.get("location"), "location", 200)
    if "signup_deadline" in body or not partial:
        out["signup_deadline"] = _instant(body.get("signup_deadline"), "signup_deadline")
    if "note" in body or not partial:
        out["note"] = _text(body.get("note"), "note", 2000)
    return out


def _change(user: Dict[str, Any], action: str, before: Any, after: Any) -> Dict[str, Any]:
    return {"at": _now().isoformat(), "by": user.get("id"), "action": action, "before": before, "after": after}


async def create(db, user: Dict[str, Any], barn_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    _require_management(user, barn_id)
    body = dict(body or {})
    request_id = body.pop("request_id", None)
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise _bad("request_id is 6 to 100 letters, digits, _ . : or -.")
    fields = _fields(body, partial=False)
    await ensure_indexes(db)
    existing = await db[COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if existing:   # the same create, retried
        return {"group_visit": existing, "replayed": True}
    now = _now().isoformat()
    row = {"id": f"cgv_{uuid.uuid4().hex[:24]}", "barn_id": barn_id, **fields, "status": DRAFT, "roster": [],
           "version": 1, "send_version": 0, "request_id": None, "visit_id": None, "requests": [],
           "resend_needed": False, "history": [_change(user, "created", None, fields)], "created_at": now,
           "created_by": user.get("id"), "create_request_id": request_id}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        existing = await db[COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
        if existing:
            return {"group_visit": existing, "replayed": True}
        raise
    return {"group_visit": row, "replayed": False}


async def _load(db, barn_id: str, gid: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": gid, "barn_id": barn_id}, {"_id": 0}) if isinstance(gid, str) else None
    if not row:
        raise HTTPException(404, "Group visit not found")
    return row


async def _request_state(db, user: Dict[str, Any], row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The live request, read as the manager acting now (Providers' get), or None."""
    if not row.get("request_id"):
        return None
    from core import provider_visit_requests as pvr
    try:
        return await pvr.get(db, user, row["request_id"])
    except HTTPException:
        return None


async def _write(db, row: Dict[str, Any], update: Dict[str, Any], change: Dict[str, Any]) -> Dict[str, Any]:
    """A compare-and-set on the row's version; every change is kept with its before and after."""
    result = await db[COLLECTION].update_one(
        {"id": row["id"], "version": row["version"]},
        {"$set": {**update, "version": row["version"] + 1}, "$push": {"history": change}})
    if result.matched_count != 1:
        raise _bad("The group visit changed meanwhile; reload it.", 409, "group_visit_changed")
    return await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})


async def _editable(db, user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """Whether the roster and timing may still change, and whether a change waits for a new send.

    Before sending: freely. After sending, while the request is open: the change is held until management sends
    again (which withdraws the open request and sends the next version). Once the provider has planned the visit,
    or after cancelling: changes are refused (rescheduling and cancelling a planned visit are the provider's)."""
    if row.get("status") == CANCELLED:
        raise _bad("This group visit was cancelled.", 409, "group_visit_closed")
    if row.get("status") != SENT:
        return False
    state = await _request_state(db, user, row)
    if state and state.get("visit_id"):
        raise _bad("The provider has planned this visit; changes are the provider's now.", 409,
                   "group_visit_planned")
    return bool(state and state.get("status") == "open")


async def edit(db, user: Dict[str, Any], barn_id: str, gid: str, body: Dict[str, Any],
               expected_version: Any) -> Dict[str, Any]:
    _require_management(user, barn_id)
    row = await _load(db, barn_id, gid)
    if expected_version != row["version"]:
        raise _bad("The group visit changed meanwhile; reload it.", 409, "group_visit_changed")
    fields = _fields(body or {}, partial=True)
    changed = {k: v for k, v in fields.items() if row.get(k) != v}
    if not changed:
        return {"group_visit": row, "changed": False}
    held = await _editable(db, user, row)
    update = dict(changed)
    if held:
        update["resend_needed"] = True
    before = {k: row.get(k) for k in changed}
    return {"group_visit": await _write(db, row, update, _change(user, "edited", before, changed)), "changed": True}


def _row_for(roster: List[Dict[str, Any]], horse_id: str) -> Optional[Dict[str, Any]]:
    return next((r for r in roster if r.get("horse_id") == horse_id), None)


async def _horse_in_barn(db, barn_id: str, horse_id: Any) -> Dict[str, Any]:
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0}) \
        if isinstance(horse_id, str) else None
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def set_roster(db, user: Dict[str, Any], barn_id: str, gid: str, horse_id: str,
                     body: Dict[str, Any]) -> Dict[str, Any]:
    """Management adds a horse or changes its row: checked, the service it needs, its place in the order."""
    _require_management(user, barn_id)
    row = await _load(db, barn_id, gid)
    await _horse_in_barn(db, barn_id, horse_id)
    held = await _editable(db, user, row)
    body = body or {}
    unknown = sorted(set(body) - {"checked", "need", "order"})
    if unknown:
        raise _bad(f"Not a roster field: {', '.join(unknown)}.")
    roster = [dict(r) for r in row.get("roster") or []]
    current = _row_for(roster, horse_id)
    before = dict(current) if current else None
    if current is None:
        if len(roster) >= MAX_HORSES:
            raise _bad(f"A group visit holds at most {MAX_HORSES} horses.")
        current = {"horse_id": horse_id, "checked": True, "need": None, "order": None,
                   "added_by_kind": "management", "added_by": user.get("id"), "added_at": _now().isoformat(),
                   "late": False, "review": None}
        roster.append(current)
    if "checked" in body:
        if not isinstance(body["checked"], bool):
            raise _bad("checked is true or false.")
        current["checked"] = body["checked"]
        if current.get("late") and current.get("review") is None:
            current["review"] = "included" if body["checked"] else "declined"   # checking it is the review
    if "need" in body:
        current["need"] = _text(body.get("need"), "need", 500)
    if "order" in body:
        order = body.get("order")
        if order is not None and (not isinstance(order, int) or isinstance(order, bool) or not 1 <= order <= 999):
            raise _bad("order is a whole number from 1 to 999, or null.")
        current["order"] = order
    update: Dict[str, Any] = {"roster": roster}
    if held:
        update["resend_needed"] = True
    return {"group_visit": await _write(db, row, update, _change(user, "roster_set", before, dict(current)))}


async def remove_from_roster(db, user: Dict[str, Any], barn_id: str, gid: str, horse_id: str) -> Dict[str, Any]:
    _require_management(user, barn_id)
    row = await _load(db, barn_id, gid)
    held = await _editable(db, user, row)
    roster = [dict(r) for r in row.get("roster") or []]
    current = _row_for(roster, horse_id)
    if current is None:
        raise HTTPException(404, "That horse is not on this group visit.")
    update: Dict[str, Any] = {"roster": [r for r in roster if r.get("horse_id") != horse_id]}
    if held:
        update["resend_needed"] = True
    return {"group_visit": await _write(db, row, update, _change(user, "roster_removed", current, None))}


async def sign_up(db, user: Dict[str, Any], barn_id: str, gid: str, horse_id: str,
                  body: Dict[str, Any]) -> Dict[str, Any]:
    """The horse's owner side adds its own horse. After the sign-up deadline the row is late and stays unchecked
    until management reviews it; nothing is charged or included on its own."""
    from core import care_item_instructions as cii
    row = await _load(db, barn_id, gid)
    horse = await _horse_in_barn(db, barn_id, horse_id)
    await cii._require_owner_side(db, user, horse, barn_id)   # the owner side, never the minor themselves
    if row.get("status") != DRAFT:
        raise _bad("Sign-up is closed: the barn has sent this group visit.", 409, "group_visit_signup_closed")
    roster = [dict(r) for r in row.get("roster") or []]
    if _row_for(roster, horse_id):
        raise _bad("This horse is already on the group visit.", 409, "group_visit_already_on")
    if len(roster) >= MAX_HORSES:
        raise _bad(f"A group visit holds at most {MAX_HORSES} horses.")
    deadline = row.get("signup_deadline")
    late = bool(deadline) and _now() > datetime.fromisoformat(deadline)
    entry = {"horse_id": horse_id, "checked": not late, "need": _text((body or {}).get("need"), "need", 500),
             "order": None, "added_by_kind": "owner_side", "added_by": user.get("id"),
             "added_at": _now().isoformat(), "late": late, "review": None}
    roster.append(entry)
    saved = await _write(db, row, {"roster": roster}, _change(user, "signed_up", None, dict(entry)))
    return {"group_visit": owner_view(saved, [horse_id]), "late": late}


async def send(db, user: Dict[str, Any], barn_id: str, gid: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Send the checked horses to the provider as one visit request (Providers' create, as the organiser). An open
    request from an earlier version is withdrawn first; the new one is the next version."""
    from core import provider_visit_requests as pvr
    _require_management(user, barn_id)
    if not pvr.enabled():
        raise _bad("Provider visit requests are not switched on here.", 409, "visit_requests_off")
    row = await _load(db, barn_id, gid)
    if row.get("status") == CANCELLED:
        raise _bad("This group visit was cancelled.", 409, "group_visit_closed")
    checked = [r["horse_id"] for r in sorted(row.get("roster") or [], key=lambda r: (r.get("order") or 1000))
               if r.get("checked")]
    if not checked:
        raise _bad("Check at least one horse to send.")
    pending = [r["horse_id"] for r in row.get("roster") or [] if r.get("late") and r.get("review") is None]
    if pending:
        raise _bad("Review the late sign-ups first.", 409, "group_visit_late_unreviewed")
    horses = [await _horse_in_barn(db, barn_id, h) for h in checked]
    if await pvr.is_owner_request(db, user, horses, barn_id):
        raise _bad("Every checked horse is your own: ask the provider from your horse's page instead.", 422,
                   "group_visit_own_horses")
    state = await _request_state(db, user, row)
    if state and state.get("visit_id"):
        raise _bad("The provider has planned this visit already.", 409, "group_visit_planned")
    body = body or {}
    n = row.get("send_version", 0)
    if state and state.get("status") == "open":
        if not row.get("resend_needed"):   # the same version again: Providers replays it
            n = max(n, 1)
        else:
            await pvr.withdraw(db, user, row["request_id"])
            n += 1
    else:
        n += 1
    request_body = {"horse_ids": checked, "category": row["category"], "service": row["service"],
                    "preferred_timing": row["timing"], "provider_user_id": row["provider_user_id"],
                    "respond_by": body.get("respond_by"), "note": row.get("note"),
                    "operation_id": f"cgv-{row['id']}-v{n}", "source": {"kind": "care_group_visit", "id": row["id"]}}
    made = await pvr.create(db, user, request_body)
    requests = list(row.get("requests") or [])
    if not any(r.get("request_id") == made["id"] for r in requests):
        requests.append({"version": n, "request_id": made["id"], "sent_at": _now().isoformat(),
                         "sent_by": user.get("id"), "horse_ids": checked})
    fresh = await _load(db, barn_id, gid)
    saved = await _write(db, fresh, {"status": SENT, "send_version": n, "request_id": made["id"],
                                     "requests": requests, "resend_needed": False},
                         _change(user, "sent", {"request_id": row.get("request_id"), "version": row.get("send_version")},
                                 {"request_id": made["id"], "version": n, "horse_ids": checked}))
    return {"group_visit": saved, "request": made}


async def cancel(db, user: Dict[str, Any], barn_id: str, gid: str, reason: Any) -> Dict[str, Any]:
    """Management cancels the group visit; an open request is withdrawn. A planned visit is the provider's to
    cancel, so cancelling here is refused once the provider has planned it."""
    from core import provider_visit_requests as pvr
    _require_management(user, barn_id)
    row = await _load(db, barn_id, gid)
    if row.get("status") == CANCELLED:
        return {"group_visit": row}
    state = await _request_state(db, user, row)
    if state and state.get("visit_id"):
        raise _bad("The provider has planned this visit; ask them to cancel it.", 409, "group_visit_planned")
    if state and state.get("status") == "open":
        await pvr.withdraw(db, user, row["request_id"])
    why = _text(reason, "reason", 500)
    fresh = await _load(db, barn_id, gid)
    return {"group_visit": await _write(db, fresh, {"status": CANCELLED, "cancel_reason": why},
                                        _change(user, "cancelled", {"status": row.get("status")},
                                                {"status": CANCELLED, "reason": why}))}


async def _visit_timing(db, horse: Dict[str, Any], visit_id: str, *, owner: bool) -> Optional[Dict[str, Any]]:
    from core import provider_visits as pv
    for visit in await pv.for_horse(db, horse, owner=owner, provider_words=False):
        if visit.get("id") == visit_id:
            return {k: visit.get(k) for k in ("id", "timing", "state", "missed", "timing_history") if k in visit}
    return None


async def management_view(db, user: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in row.items() if k != "create_request_id"}
    state = await _request_state(db, user, row)
    out["request"] = state
    out["visit"] = None
    if state and state.get("visit_id") and row.get("visit_id") != state["visit_id"]:
        # Care keeps the link to the visit the provider planned (its own field), so the owner side can read it.
        await db[COLLECTION].update_one({"id": row["id"], "request_id": row.get("request_id")},
                                        {"$set": {"visit_id": state["visit_id"]}})
        out["visit_id"] = state["visit_id"]
    if state and state.get("visit_id"):
        first = next((r["horse_id"] for r in row.get("roster") or [] if r.get("checked")), None)
        horse = await db.horses.find_one({"id": first}, {"_id": 0}) if first else None
        out["visit"] = await _visit_timing(db, horse, state["visit_id"], owner=False) if horse else None
    return out


def owner_view(row: Dict[str, Any], horse_ids: List[str]) -> Dict[str, Any]:
    """The owner side sees its own horses' rows and the visit's arrangements, nothing about other horses."""
    keep = ("id", "category", "service", "timing", "location", "signup_deadline", "status", "provider_user_id")
    out = {k: row.get(k) for k in keep}
    out["roster"] = [{k: r.get(k) for k in ("horse_id", "checked", "need", "late", "review")}
                     for r in row.get("roster") or [] if r.get("horse_id") in horse_ids]
    return out


async def _own_horse_ids(db, user: Dict[str, Any], barn_id: str) -> List[str]:
    from core import care_item_instructions as cii
    rows = await db.horses.find({"barn_id": barn_id}, {"_id": 0}).to_list(2000)
    return [h["id"] for h in rows if await cii.speaks_for_horse(db, user, h, barn_id)]


async def _visit_for_owner(db, row: Dict[str, Any], mine: List[str]) -> Optional[Dict[str, Any]]:
    """For the owner side, the planned visit's timing for one of their horses on it (Providers' owner view of the
    horse), through the visit link Care keeps (it reads no Providers collection itself)."""
    if not row.get("visit_id"):
        return None
    on_it = [r["horse_id"] for r in row.get("roster") or [] if r.get("checked") and r.get("horse_id") in mine]
    horse = await db.horses.find_one({"id": on_it[0]}, {"_id": 0}) if on_it else None
    return await _visit_timing(db, horse, row["visit_id"], owner=True) if horse else None


async def get(db, user: Dict[str, Any], barn_id: str, gid: str) -> Dict[str, Any]:
    row = await _load(db, barn_id, gid)
    if _is_management(user, barn_id):
        return await management_view(db, user, row)
    mine = await _own_horse_ids(db, user, barn_id)
    if not mine:
        raise HTTPException(404, "Group visit not found")
    out = owner_view(row, mine)
    out["visit"] = await _visit_for_owner(db, row, mine)
    return out


async def list_for(db, user: Dict[str, Any], barn_id: str) -> List[Dict[str, Any]]:
    """Management: every group visit in the barn. The owner side: open ones (still taking sign-ups) and any its
    horses are on, shown as the owner view."""
    if _is_management(user, barn_id):
        return await db[COLLECTION].find({"barn_id": barn_id}, {"_id": 0, "create_request_id": 0}) \
            .sort("created_at", -1).to_list(200)
    mine = await _own_horse_ids(db, user, barn_id)
    if not mine:
        return []
    rows = await db[COLLECTION].find({"barn_id": barn_id, "$or": [{"status": DRAFT}, {"roster.horse_id": {"$in": mine}}]},
                                     {"_id": 0}).sort("created_at", -1).to_list(200)
    return [owner_view(r, mine) for r in rows if r.get("status") != CANCELLED or
            any(x.get("horse_id") in mine for x in r.get("roster") or [])]
