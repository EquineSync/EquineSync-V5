"""Guided temporary requests (FF-46-R005, founder decision QR-077).
Behind ``PROVIDER_FEATURES=temporary_requests``.

QR-077 (accepted 5 Oct 2026): "Guide temporary requests through the requested
service or change, start and end dates, relevant instructions or attachments,
and the requested arrangement afterward or a request for staff review. The
authorized manager or trainer reviews the details and makes the approved
arrangement clear. Care-instruction changes follow existing care-approval
rules. Reaching the end date does not silently restore outdated instructions
or imply that requested work was completed."

So:

* A horse's adult owner asks for a temporary ``service`` (optionally naming a
  provider who holds an active grant for the horse) or a temporary
  ``care_change``, with start and end dates, instructions, optional horse
  documents, and either the arrangement wanted afterwards or a request that
  staff review what happens afterwards.
* The barn's management (admin, barn owner, barn manager) or the horse's
  assigned trainer decides it; never the requester. Approving a service needs
  the approved arrangement written out, and may adjust the dates.
* A ``care_change`` is never approved here: it is declined or sent to care
  approval, and nothing in this module writes care instructions, tasks or
  medication records.
* Once approved, the request is ``upcoming``, ``in_effect`` or ``ended`` by the
  barn's local date. Ending changes nothing: it restores no instruction and
  marks no work done. The view says so.

Recurring arrangements (the other half of FF-46-R005) are not covered by
QR-077 and are not built here.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import provider_features
from core.account_memberships import principal_is_current
from core.barn_clock import barn_zone
from core.barn_scope import BARN_MANAGEMENT_ROLES
from core.leasee_grants import is_assigned_trainer, is_owner_of
from core.minor_communication import resolve_minor_recipients
from core.tenancy import resolve_barn_id

FEATURE = "temporary_requests"
COLLECTION = "temporary_requests"
KINDS = ("service", "care_change")
AFTERWARD_MODES = ("arrangement", "staff_review")
MAX_DOCUMENTS = 10
ENDED_NOTE = ("This request has ended. Nothing was restored or marked done automatically; "
              "check the horse's current instructions and the approved arrangement afterward.")
_PRINCIPAL = {"_id": 0, "id": 1, "role": 1, "barn_id": 1, "account_status": 1, "status": 1,
              "role_status": 1, "disabled": 1}


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _day(value: Any, field: str) -> str:
    try:
        parsed = date.fromisoformat(str(value).strip())
    except (ValueError, TypeError):
        raise HTTPException(422, f"{field} must be a date (YYYY-MM-DD)") from None
    if not 2000 <= parsed.year < 2100:
        raise HTTPException(422, f"{field} must be between 2000 and 2099")
    return parsed.isoformat()


def _dates(start: Any, end: Any) -> Dict[str, str]:
    s, e = _day(start, "start_date"), _day(end, "end_date")
    if e < s:
        raise HTTPException(422, "end_date is before start_date")
    return {"start_date": s, "end_date": e}


def _text(value: Any, limit: int) -> Optional[str]:
    return (str(value or "").strip()[:limit]) or None


async def _current(db, uid: str) -> Optional[Dict[str, Any]]:
    me = await db.users.find_one({"id": uid}, _PRINCIPAL)
    return me if principal_is_current(me) else None


def may_decide(user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """The authorized manager (of the horse's barn) or the horse's trainer."""
    if is_assigned_trainer(user, horse):
        return True
    return (user.get("role") in BARN_MANAGEMENT_ROLES
            and resolve_barn_id(user) == horse.get("barn_id"))


async def _documents(db, horse: Dict[str, Any], ids: List[str]) -> List[Dict[str, Any]]:
    wanted = list(dict.fromkeys(str(i) for i in (ids or [])))
    if len(wanted) > MAX_DOCUMENTS:
        raise HTTPException(422, f"At most {MAX_DOCUMENTS} documents.")
    if not wanted:
        return []
    rows = await db.horse_documents.find(
        {"id": {"$in": wanted}, "horse_id": horse.get("id"), "barn_id": horse.get("barn_id"),
         "status": "uploaded"}, {"_id": 0, "id": 1, "title": 1}).to_list(len(wanted))
    if len(rows) != len(wanted):
        raise HTTPException(422, "Each document must be an uploaded document on this horse.")
    return [{"id": r["id"], "title": r.get("title")} for r in rows]


async def _provider(db, horse: Dict[str, Any], provider_user_id: Optional[str]) -> Optional[str]:
    if not provider_user_id:
        return None
    grant = await db.horse_provider_assignments.find_one(
        {"horse_id": horse.get("id"), "provider_user_id": provider_user_id, "status": "active"}, {"_id": 1})
    if not grant:
        raise HTTPException(422, "That provider does not hold an active grant for this horse.")
    return provider_user_id


async def ensure_indexes(db) -> None:
    """Idempotent; called before each write so lifespan.py needs no edit."""
    await db[COLLECTION].create_index("id", unique=True, name="temporary_requests_id")
    await db[COLLECTION].create_index([("horse_id", 1), ("barn_id", 1), ("created_at", -1)],
                                      name="temporary_requests_by_horse")
    await db[COLLECTION].create_index([("provider_user_id", 1), ("status", 1)], name="temporary_requests_by_provider")


async def create(db, user, horse: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    uid = user.get("id")
    if not is_owner_of(user, horse) or not await _current(db, uid):
        raise HTTPException(403, "The horse's owner makes a temporary request.")
    if await resolve_minor_recipients(db, barn_id=horse.get("barn_id"), user_ids=[uid]):
        raise HTTPException(403, "A minor's temporary request is made by a guardian, which is not built yet.")
    kind = body.get("kind")
    if kind not in KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(KINDS)}")
    what = _text(body.get("requested"), 300)
    if not what:
        raise HTTPException(422, "Say what service or change is requested.")
    afterward = body.get("afterward") or {}
    mode = afterward.get("mode")
    if mode not in AFTERWARD_MODES:
        raise HTTPException(422, f"afterward.mode must be one of: {', '.join(AFTERWARD_MODES)}")
    after_text = _text(afterward.get("arrangement"), 1000)
    if mode == "arrangement" and not after_text:
        raise HTTPException(422, "Describe the arrangement wanted afterward, or ask for staff review.")
    if body.get("provider_user_id") and kind != "service":
        raise HTTPException(422, "Only a service request names a provider.")
    provider_id = await _provider(db, horse, body.get("provider_user_id"))
    ts = _now()
    row = {
        "id": f"tmpr_{uuid.uuid4().hex[:24]}", "horse_id": horse["id"], "horse_name": horse.get("name"),
        "barn_id": horse.get("barn_id"), "kind": kind, "requested": what,
        "provider_user_id": provider_id,
        "requested_dates": _dates(body.get("start_date"), body.get("end_date")),
        "instructions": _text(body.get("instructions"), 2000),
        "documents": await _documents(db, horse, body.get("document_ids") or []),
        "afterward_requested": {"mode": mode, "arrangement": after_text if mode == "arrangement" else None},
        "requested_by": uid, "created_at": ts, "status": "pending", "decision": None,
    }
    await ensure_indexes(db)
    await db[COLLECTION].insert_one(dict(row))
    return await view(db, row)


async def decide(db, user, horse: Dict[str, Any], request_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": request_id, "horse_id": horse.get("id"),
                                         "barn_id": horse.get("barn_id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Request not found")
    uid = user.get("id")
    if not may_decide(user, horse) or not await _current(db, uid):
        raise HTTPException(403, "The barn's manager or the horse's trainer decides this request.")
    if row["requested_by"] == uid:
        raise HTTPException(403, "The requester does not decide their own request.")
    decision = body.get("decision")
    allowed = ("approve", "decline") if row["kind"] == "service" else ("send_to_care_approval", "decline")
    if decision not in allowed:
        if row["kind"] == "care_change" and decision == "approve":
            raise HTTPException(422, "Care-instruction changes follow care approval; send this to care approval.")
        raise HTTPException(422, f"decision must be one of: {', '.join(allowed)}")
    record: Dict[str, Any] = {"by": uid, "at": _now(), "reason": _text(body.get("reason"), 1000)}
    if decision == "approve":
        arrangement = _text(body.get("approved_arrangement"), 1000)
        if not arrangement:
            raise HTTPException(422, "Write out the approved arrangement, including what happens afterward.")
        dates = row["requested_dates"]
        record.update({"approved_arrangement": arrangement,
                       "approved_dates": _dates(body.get("start_date") or dates["start_date"],
                                                body.get("end_date") or dates["end_date"])})
        status = "approved"
    elif decision == "decline":
        if not record["reason"]:
            raise HTTPException(422, "Give a reason for declining.")
        status = "declined"
    else:
        status = "care_approval_needed"
    # Only a pending request is decided, once: the status filter is the guard.
    result = await db[COLLECTION].update_one({"id": request_id, "status": "pending"},
                                             {"$set": {"status": status, "decision": record}})
    if result.matched_count != 1:
        raise HTTPException(409, "This request has already been decided.")
    return await view(db, await db[COLLECTION].find_one({"id": request_id}, {"_id": 0}))


async def withdraw(db, user, horse: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    result = await db[COLLECTION].update_one(
        {"id": request_id, "horse_id": horse.get("id"), "requested_by": user.get("id"), "status": "pending"},
        {"$set": {"status": "withdrawn", "withdrawn_at": _now()}})
    if result.matched_count != 1:
        raise HTTPException(409, "Only your own pending request can be withdrawn.")
    return await view(db, await db[COLLECTION].find_one({"id": request_id}, {"_id": 0}))


def phase(row: Dict[str, Any], today: str) -> Optional[str]:
    if row.get("status") != "approved":
        return None
    dates = ((row.get("decision") or {}).get("approved_dates")) or {}
    start, end = dates.get("start_date"), dates.get("end_date")
    if not start or not end:
        return None
    if today < start:
        return "upcoming"
    return "in_effect" if today <= end else "ended"


async def _today(db, barn_id: Optional[str]) -> str:
    return datetime.now(await barn_zone(db, barn_id)).date().isoformat()


async def view(db, row: Dict[str, Any], today: Optional[str] = None) -> Dict[str, Any]:
    today = today or await _today(db, row.get("barn_id"))
    out = {k: v for k, v in row.items() if k != "_id"}
    out["phase"] = phase(row, today)
    out["note"] = ENDED_NOTE if out["phase"] == "ended" else None
    return out


async def for_horse(db, horse: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"horse_id": horse.get("id"), "barn_id": horse.get("barn_id")},
                                     {"_id": 0}).sort("created_at", -1).to_list(200)
    today = await _today(db, horse.get("barn_id"))
    return [await view(db, r, today) for r in rows]


async def for_provider(db, user) -> List[Dict[str, Any]]:
    """Approved service requests naming this provider, on horses they still hold a grant for."""
    uid = user.get("id")
    granted = await db.horse_provider_assignments.distinct("horse_id", {"provider_user_id": uid, "status": "active"})
    rows = await db[COLLECTION].find({"provider_user_id": uid, "status": "approved",
                                      "horse_id": {"$in": granted}}, {"_id": 0}).sort("created_at", -1).to_list(200)
    out = []
    for r in rows:
        v = await view(db, r)
        out.append({k: v.get(k) for k in ("id", "horse_id", "horse_name", "kind", "requested", "instructions",
                                          "decision", "phase", "note")})
    return out
