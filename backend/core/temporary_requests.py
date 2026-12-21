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
  assigned trainer, each acting from the horse's barn, decides it; never the
  requester, and never a custodian the owner removed from the horse (FD-27).
  Approving a service needs the approved arrangement written out, and may
  adjust the dates, but not to an end date already past.
* A ``care_change`` is never approved here: it is declined or marked
  ``care_approval_needed``, which tells staff to record the change through the
  horse's care plan. Nothing in this module writes care instructions, tasks
  or medication records.
* A named provider must currently be granted the horse (``provider_grants``:
  every assignment shape, FD-27 ledger grants, categories, disabled barns) at
  the barn it is in now: a move leaves the old barn's assignments behind. They
  read only approved requests naming them, while that grant lasts and the owner
  hasn't removed them from the horse.
* ``options`` tells the owner's form whether a request would be taken from
  them, and which providers and documents it could name, by the same tests
  ``create`` applies.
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
from core.leasee_grants import _known_minor, is_assigned_trainer, is_owner_of
from core.care_item_instructions import stopped_as_a_minor
from core.provider_access import ACTIVE_GRANT_STATUS, grant_horse_filter, is_provider_user, provider_grants
from core.tenancy import resolve_barn_id

FEATURE = "temporary_requests"
COLLECTION = "temporary_requests"
KINDS = ("service", "care_change")
AFTERWARD_MODES = ("arrangement", "staff_review")
MAX_DOCUMENTS = 10
MAX_OFFERED = 100   # the most documents one form lists, newest first; it says when there are more
NOT_THE_OWNER, MINOR, AGE_UNKNOWN = "not_the_owner", "minor", "age_unknown"
# The words OwnerTemporaryRequestSubmission.jsx shows for each reason (WHY_NOT), so the form and a refused send agree.
REFUSED = {
    MINOR: "A temporary request can't be made from an account for someone under 18. Ask the barn about what your horse "
           "needs.",
    AGE_UNKNOWN: "A temporary request can't be made here, because we can't confirm your age. Ask the barn about what "
                 "your horse needs.",
}
ENDED_NOTE = ("This request has ended. Nothing was restored or marked done automatically; "
              "check the horse's current instructions and the approved arrangement afterward.")
CARE_NOTE = ("Care-instruction changes follow care approval: record this change through the horse's care plan. "
             "Nothing here changed the horse's instructions.")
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
    """The authorized manager or the horse's trainer, acting from the horse's
    barn. The route refuses a custodian the owner removed before this runs."""
    if resolve_barn_id(user) != horse.get("barn_id"):
        return False
    return is_assigned_trainer(user, horse) or user.get("role") in BARN_MANAGEMENT_ROLES


async def why_not_ask(db, user: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """None when this person may ask for the horse now, else why not. ``create`` and ``options`` both ask here, so the
    form is offered exactly where a request would be taken."""
    if not is_owner_of(user, horse) or not await _current(db, user.get("id")):
        return NOT_THE_OWNER
    if not await stopped_as_a_minor(db, user, horse.get("barn_id")):
        return None
    # Each age record is read on its own, so someone recorded as a minor isn't told their age is missing.
    return MINOR if await _known_minor(db, user["id"], horse.get("barn_id") or "") else AGE_UNKNOWN


def _attachable(horse: Dict[str, Any]) -> Dict[str, Any]:
    return {"horse_id": horse.get("id"), "barn_id": horse.get("barn_id"), "status": "uploaded", "archived_at": None}


async def _documents(db, horse: Dict[str, Any], ids: List[str]) -> List[Dict[str, Any]]:
    wanted = list(dict.fromkeys(str(i) for i in (ids or [])))
    if len(wanted) > MAX_DOCUMENTS:
        raise HTTPException(422, f"At most {MAX_DOCUMENTS} documents.")
    if not wanted:
        return []
    rows = await db.horse_documents.find(
        {"id": {"$in": wanted}, **_attachable(horse)}, {"_id": 0, "id": 1, "title": 1}).to_list(len(wanted))
    if len(rows) != len(wanted):
        raise HTTPException(422, "Each document must be an uploaded document on this horse.")
    return [{"id": r["id"], "title": r.get("title")} for r in rows]


async def _granted_provider(db, horse: Dict[str, Any], provider_user_id: str) -> Optional[Dict[str, Any]]:
    """The provider's account, while it is current and holds an active grant for this horse at its present barn, and
    the owner hasn't removed them from the horse (FD-27)."""
    from core import horse_ledger_grants as hlg
    provider = await _current(db, provider_user_id)
    full = provider and await db.users.find_one({"id": provider["id"]}, {"_id": 0})
    if not full or not is_provider_user(full) or hlg.is_removed_custodian(full, horse):
        return None
    here = any(g.get("horse_id") == horse.get("id") and g.get("barn_id") in (None, "", horse.get("barn_id"))
               for g in await provider_grants(db, full))
    return full if here else None


async def _provider(db, horse: Dict[str, Any], provider_user_id: Optional[str]) -> Optional[str]:
    if not provider_user_id:
        return None
    if not await _granted_provider(db, horse, str(provider_user_id)):
        raise HTTPException(422, "That provider can't be named on a request for this horse now.")
    return provider_user_id


def _name(account: Optional[Dict[str, Any]]) -> Optional[str]:
    if account is None:
        return None
    return _text(account.get("full_name"), 200) or _text(account.get("business_name"), 200) or "A provider with no name"


async def _providers(db, horse: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The providers this horse's owner can name: everyone an assignment or an FD-27 grant on the horse may lead to,
    kept only where ``create`` would accept them."""
    from core import horse_ledger_grants as hlg
    rows = await db.horse_provider_assignments.find(
        {"horse_id": horse["id"], "status": ACTIVE_GRANT_STATUS},
        {"_id": 0, "provider_user_id": 1, "provider_user_ids": 1, "provider_id": 1}).to_list(500)
    grants = await db[hlg.COLLECTION].find(
        {"horse_id": horse["id"], "category": hlg.CATEGORY_PROVIDER, "status": hlg.STATUS_ACTIVE},
        {"_id": 0, "grantee_user_id": 1}).to_list(500)
    ids = {r.get("provider_user_id") for r in rows} | {g.get("grantee_user_id") for g in grants}
    for r in rows:
        ids.update(r.get("provider_user_ids") or [])
    # A barn's directory entry is linked to an account by id or by its email (provider_service_provider_ids).
    entries = await db.service_providers.find(
        {"id": {"$in": sorted({r["provider_id"] for r in rows if isinstance(r.get("provider_id"), str)})}},
        {"_id": 0, "provider_user_id": 1, "user_id": 1, "linked_user_id": 1, "email": 1}).to_list(500)
    for e in entries:
        ids.update(e.get(f) for f in ("provider_user_id", "user_id", "linked_user_id"))
    emails = sorted({e["email"] for e in entries if isinstance(e.get("email"), str) and e["email"]})
    if emails:
        ids.update(u["id"] for u in await db.users.find({"email": {"$in": emails}}, {"_id": 0, "id": 1}).to_list(500))
    out = []
    for uid in sorted(i for i in ids if isinstance(i, str) and i):
        account = await _granted_provider(db, horse, uid)
        if account:
            out.append({"id": uid, "name": _name(account)})
    return sorted(out, key=lambda p: (p["name"].lower(), p["id"]))


async def options(db, user, horse: Dict[str, Any]) -> Dict[str, Any]:
    """What the owner's form may offer: whether a request would be taken from them now, and the providers and documents
    it could name. Nothing is listed for someone whose request would be refused."""
    from core import horse_documents as docs
    why_not = await why_not_ask(db, user, horse)
    if why_not == NOT_THE_OWNER:
        raise HTTPException(403, "The horse's owner makes a temporary request.")
    out: Dict[str, Any] = {"horse_id": horse["id"], "may_ask": why_not is None, "why_not": why_not,
                           "providers": [], "documents": [], "more_documents": False, "max_documents": MAX_DOCUMENTS}
    if why_not is None:
        rows = await db.horse_documents.find(_attachable(horse), {"_id": 0, "id": 1, "title": 1}) \
            .sort("created_at", -1).to_list(MAX_OFFERED + 1)
        out["more_documents"] = len(rows) > MAX_OFFERED
        listed = await docs.document_refs_for_reader(db, user, horse["id"], rows[:MAX_OFFERED], id_key="id")
        out["documents"] = [{"id": d["id"], "title": d["title"]} for d in listed if d.get("available") is not False]
        out["providers"] = await _providers(db, horse)
    return out


async def ensure_indexes(db) -> None:
    """Idempotent; called before each write so lifespan.py needs no edit."""
    await db[COLLECTION].create_index("id", unique=True, name="temporary_requests_id")
    await db[COLLECTION].create_index([("horse_id", 1), ("barn_id", 1), ("created_at", -1)],
                                      name="temporary_requests_by_horse")
    await db[COLLECTION].create_index([("provider_user_id", 1), ("status", 1)], name="temporary_requests_by_provider")


async def create(db, user, horse: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    uid = user.get("id")
    why_not = await why_not_ask(db, user, horse)
    if why_not == NOT_THE_OWNER:
        raise HTTPException(403, "The horse's owner makes a temporary request.")
    if why_not:
        raise HTTPException(403, REFUSED[why_not])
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
    return await view(db, row, reader=user)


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
        approved = _dates(body.get("start_date") or dates["start_date"], body.get("end_date") or dates["end_date"])
        if approved["end_date"] < await _today(db, horse.get("barn_id")):
            raise HTTPException(422, "The end date has passed; approve it with current dates or decline it.")
        record.update({"approved_arrangement": arrangement, "approved_dates": approved})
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
    return await view(db, await db[COLLECTION].find_one({"id": request_id}, {"_id": 0}), reader=user)


async def withdraw(db, user, horse: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    result = await db[COLLECTION].update_one(
        {"id": request_id, "horse_id": horse.get("id"), "requested_by": user.get("id"), "status": "pending"},
        {"$set": {"status": "withdrawn", "withdrawn_at": _now()}})
    if result.matched_count != 1:
        raise HTTPException(409, "Only your own pending request can be withdrawn.")
    return await view(db, await db[COLLECTION].find_one({"id": request_id}, {"_id": 0}), reader=user)


def phase(row: Dict[str, Any], today: str) -> Optional[str]:
    decision = row.get("decision")
    if row.get("status") != "approved" or not isinstance(decision, dict):
        return None
    dates = decision.get("approved_dates") if isinstance(decision.get("approved_dates"), dict) else {}
    start, end = dates.get("start_date"), dates.get("end_date")
    if not start or not end:
        return None
    if today < start:
        return "upcoming"
    return "in_effect" if today <= end else "ended"


async def _today(db, barn_id: Optional[str]) -> str:
    return datetime.now(await barn_zone(db, barn_id)).date().isoformat()


async def view(db, row: Dict[str, Any], today: Optional[str] = None, *, reader: Dict[str, Any],
               _may_list: Optional[Dict[str, bool]] = None,
               _names: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Any]:
    """The request as ``reader`` sees it. A named provider's name is their account's, read now, and None once that
    account isn't current. FF-31-R006: each named document's title is the document's own, read now,
    and only while it is still listed and the reader may list the horse's documents; otherwise the id stays with no
    title (horse_documents ``document_refs_for_reader``)."""
    from core import horse_documents as docs
    today = today or await _today(db, row.get("barn_id"))
    out = {k: v for k, v in row.items() if k != "_id"}
    if out.get("documents"):
        out["documents"] = await docs.document_refs_for_reader(db, reader, row.get("horse_id"), out["documents"],
                                                               id_key="id", _may_list=_may_list)
    named = out.get("provider_user_id")
    if named:
        names = _names if _names is not None else {}
        if named not in names:
            names[named] = _name(await _current(db, named) and await db.users.find_one(
                {"id": named}, {"_id": 0, "full_name": 1, "business_name": 1}))
        out["provider_name"] = names[named]
    out["phase"] = phase(row, today)
    out["note"] = (ENDED_NOTE if out["phase"] == "ended"
                   else CARE_NOTE if row.get("status") == "care_approval_needed" else None)
    return out


async def for_horse(db, horse: Dict[str, Any], reader: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"horse_id": horse.get("id"), "barn_id": horse.get("barn_id")},
                                     {"_id": 0}).sort("created_at", -1).to_list(200)
    today = await _today(db, horse.get("barn_id"))
    cache: Dict[str, bool] = {}
    names: Dict[str, Optional[str]] = {}
    return [await view(db, r, today, reader=reader, _may_list=cache, _names=names) for r in rows]


async def for_provider(db, user) -> List[Dict[str, Any]]:
    """Approved service requests naming this provider, on horses they still hold a grant for at the barn the horse is
    in now, and made at that barn. Nothing on a horse whose owner has removed them (FD-27), whose assignment stays."""
    from core import horse_ledger_grants as hlg
    uid = user.get("id")
    horses = [x for x in await db.horses.find(grant_horse_filter(await provider_grants(db, user)),
                                              {"_id": 0, "id": 1, "barn_id": 1, **hlg.FENCE_FIELDS}).to_list(1000)
              if not hlg.is_removed_custodian(user, x)]
    if not horses:
        return []
    rows = await db[COLLECTION].find(
        {"provider_user_id": uid, "status": "approved",
         "$or": [{"horse_id": x["id"], "barn_id": x.get("barn_id")} for x in horses]},
        {"_id": 0}).sort("created_at", -1).to_list(200)
    out = []
    for r in rows:
        # The provider's projection below carries no documents, so none is looked up (CodeRabbit, #1544).
        v = await view(db, {**r, "documents": None}, reader=user)
        decision = v.get("decision") or {}
        out.append({**{k: v.get(k) for k in ("id", "horse_id", "horse_name", "kind", "requested", "instructions",
                                             "phase", "note")},
                    "approved_arrangement": decision.get("approved_arrangement"),
                    "approved_dates": decision.get("approved_dates")})
    return out
