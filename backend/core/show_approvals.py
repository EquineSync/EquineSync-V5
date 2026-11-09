"""core/show_approvals.py — the owner's approval to take a leased horse to a show (FF-07-R002 slice S).

Founder, 3 Nov 2026: when a leased horse is to show, the owner is told and grants the authority to take it off the
property, unless the lease grants compete-and-haul; when the lessee enters a show, the show organizer receives the
owner's name and contact. Privacy (lead, 3 Nov): the owner agrees to that before it happens, and only the owner's name
and the one contact they choose go to the organizer of that one show. Dormant behind ``HLC_FEATURES=show_approvals``.

A request names one show: a Training event (``event_id``, kind ``show``) or an outside show by name, dates and place.
The lessee of a lease in effect asks; only the owner approves (choosing email, phone or no contact to share, and
agreeing to the disclosure wording when one is shared), declines, or later revokes; the lessee may withdraw.

The approval records which of the owner's account fields is shared (a reference, never a copy of the value). Nothing
is sent to any organizer here, and no contact value goes into a notice, an audit row or a log; the value is read from
the owner's account only when the approval is viewed. ``core.lease_terms.permits(use="compete")`` answers
allowed while an approval covers the show asked about (``approval_covering``). A lease that ends closes its open
requests and approvals as ``lease_ended``.

Training wires its show-entry path to ``permits`` and reads the organizer's copy of the owner's contact through
``organizer_contact_for``; neither is done here.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import leasee_grants as grants
from core import lease_terms
from core.tenancy import resolve_barn_id

COLLECTION = "show_approvals"
REQUESTED, APPROVED, DECLINED, REVOKED, WITHDRAWN, ENDED = (
    "requested", "approved", "declined", "revoked", "withdrawn", "lease_ended")
OPEN = (REQUESTED, APPROVED)
CONTACT_KINDS = ("email", "phone", "none")   # "none": the owner shares no contact with the organizer
MAX_SHOW_DAYS = 31
NEEDS_APPROVAL = ("owner_approval_needed", "owner_disclosure_missing")


def enabled() -> bool:
    from core import hlc_features
    return hlc_features.enabled(hlc_features.SHOW_APPROVALS)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


async def _today(db, barn_id: Optional[str]) -> date:
    """Today on the barn's clock: a show's dates are the barn's days, not UTC's."""
    from core.barn_clock import barn_zone
    try:
        zone = await barn_zone(db, barn_id)
    except (TypeError, ValueError):
        zone = timezone.utc
    return now_utc().astimezone(zone).date()


def _day(value: Any, field: str) -> date:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        raise HTTPException(422, f"{field} is a date (YYYY-MM-DD)") from None


def _text(value: Any, field: str, limit: int, *, required: bool = False) -> Optional[str]:
    text = (value or "").strip() if isinstance(value, str) else None
    if value is not None and not isinstance(value, str):
        raise HTTPException(422, f"{field} is text")
    if required and not text:
        raise HTTPException(422, f"{field} is required")
    return (text or None) and text[:limit]


def view(row: Dict[str, Any], *, contact: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out = {k: row.get(k) for k in ("id", "horse_id", "lease_id", "lessee_user_id", "show", "note", "status",
                                   "decline_reason", "decided_at", "decided_by_user_id", "ended_at", "created_at",
                                   "updated_at")}
    disclosure = row.get("disclosure") or {}
    out["disclosure"] = {k: disclosure.get(k) for k in ("agreed_at", "version", "contact_kind")} if disclosure else None
    out["organizer_contact"] = contact
    return out


async def _contacts(db, rows: List[Dict[str, Any]]) -> Dict[str, Optional[Dict[str, Any]]]:
    """For each approved row that shares a contact: the owner's name and that one field, read from the owner's
    account now (privacy, lead 3 Nov: the organizer of this show only; the record holds the field's name)."""
    todays: Dict[Any, str] = {}
    for barn_id in {r.get("barn_id") for r in rows}:
        todays[barn_id] = (await _today(db, barn_id)).isoformat()
    # Shown while the show is still to come or on; a past show's approval keeps no contact on view.
    wanted = [r for r in rows if r.get("status") == APPROVED
              and ((r.get("disclosure") or {}).get("contact_kind") in ("email", "phone"))
              and str((r.get("show") or {}).get("ends_on") or "") >= todays[r.get("barn_id")]]
    owner_ids = sorted({(r.get("disclosure") or {}).get("agreed_by_user_id") for r in wanted} - {None})
    users = {u["id"]: u for u in await db.users.find(
        {"id": {"$in": owner_ids}}, {"_id": 0, "id": 1, "full_name": 1, "name": 1, "email": 1, "phone": 1}
    ).to_list(len(owner_ids) or 1)} if owner_ids else {}
    out: Dict[str, Optional[Dict[str, Any]]] = {}
    for r in wanted:
        disclosure = r["disclosure"]
        owner = users.get(disclosure.get("agreed_by_user_id")) or {}
        kind = disclosure["contact_kind"]
        value = owner.get(kind) if isinstance(owner.get(kind), str) and owner.get(kind).strip() else None
        out[r["id"]] = {"name": owner.get("full_name") or owner.get("name") or "The horse's owner", "kind": kind,
                        "value": value}
    return out


async def _view_one(db, row: Dict[str, Any]) -> Dict[str, Any]:
    return view(row, contact=(await _contacts(db, [row])).get(row["id"]))


async def _notice_to(db, horse: Dict[str, Any], user_ids: List[str], *, event: str, title: str, summary: str,
                     approval_id: str) -> None:
    """Notices through the minor rules (a minor's go with their guardians)."""
    from core import hlc_notices
    stamp = now_utc().isoformat()
    notices = [{"user_id": uid, "event_type": f"show_approval.{event}", "category": "leasee_access", "title": title,
                "summary": summary, "event_id": approval_id, "task_id": None, "subject_horse_ids": [horse["id"]],
                "occurred_at": stamp, "created_at": stamp, "read_at": None} for uid in user_ids if uid]
    routed = await hlc_notices.route_notice_batch(db, horse=horse, notices=notices)
    if routed:
        from core import in_app_notices  # C47: the one in-app notice writer (call time); route_notice_batch routed them
        await in_app_notices.insert_many(db, [{**n, "id": uuid.uuid4().hex} for n in routed], already_routed=True)


async def _owner_notice(db, horse, **kwargs) -> None:
    from core.horse_documents import owner_user_ids
    await _notice_to(db, horse, owner_user_ids(horse), **kwargs)


async def _audit(action: str, actor: Dict[str, Any], row: Dict[str, Any], **metadata) -> None:
    """Who did what to which request; never a contact value (only which kind the owner chose)."""
    from core import audit
    await audit.record(action=f"show_approval.{action}", user=actor, barn_id=row.get("barn_id"),
                       resource_type="show_approval", resource_id=row["id"],
                       metadata={"horse_id": row.get("horse_id"), "lease_id": row.get("lease_id"),
                                 "lessee_user_id": row.get("lessee_user_id"),
                                 "event_id": (row.get("show") or {}).get("event_id"), **metadata})


def _manages(actor: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    return grants.has_oversight(actor) and resolve_barn_id(actor) == horse.get("barn_id")


async def lessee_leases(db, horse: Dict[str, Any], user_id: str) -> List[Dict[str, Any]]:
    rows = await db[grants.COLLECTION].find(
        {"horse_id": horse["id"], "grant_type": grants.GRANT_TYPE, "grantee_user_id": user_id,
         "status": grants.STATUS_ACTIVE}, {"_id": 0}).to_list(20)
    return [r for r in rows if grants.effective_status(r) == grants.STATUS_ACTIVE]


async def _show_from(db, horse: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    event_id = body.get("event_id")
    if event_id is not None:
        if not isinstance(event_id, str) or not event_id.strip():
            raise HTTPException(422, "event_id is a Training event id")
        event = await db.training_events.find_one({"id": event_id, "barn_id": horse.get("barn_id")}, {"_id": 0})
        if not event or event.get("kind") != "show" or event.get("status") in ("draft", "cancelled"):
            raise HTTPException(404, "Show not found")
        if not event.get("start_date"):
            raise HTTPException(409, {"code": "show_has_no_dates", "message": "This show has no dates yet."})
        start = _day(event["start_date"], "start_date")
        end = _day(event.get("end_date") or event["start_date"], "end_date")
        name, place = event.get("title") or "Show", event.get("location")
    else:
        name = _text(body.get("name"), "name", 200, required=True)
        start = _day(body.get("starts_on"), "starts_on")
        end = _day(body.get("ends_on") or body.get("starts_on"), "ends_on")
        place = _text(body.get("location"), "location", 300)
    if end < start:
        raise HTTPException(422, "ends_on cannot be before starts_on")
    if (end - start).days + 1 > MAX_SHOW_DAYS:
        raise HTTPException(422, f"A show approval covers at most {MAX_SHOW_DAYS} days")
    return {"event_id": event_id, "name": name, "starts_on": start.isoformat(), "ends_on": end.isoformat(),
            "location": place}


_INDEXED: set = set()


async def _ensure_index(db) -> None:
    """One request per (horse, lessee, request_id), so two retries at once make one row. Made once per database."""
    from pymongo.errors import DuplicateKeyError, PyMongoError
    key = getattr(db, "name", None)
    if key in _INDEXED:
        return
    try:
        await db[COLLECTION].create_index(
            [("barn_id", 1), ("horse_id", 1), ("lessee_user_id", 1), ("request_id", 1)], unique=True,
            partialFilterExpression={"request_id": {"$type": "string"}}, name="show_approvals_request_once")
    except DuplicateKeyError:
        # Rows that already repeat a request id keep the index from building; asking still works (the find before
        # the insert answers a retry), so this is logged once rather than failing every request.
        import logging
        logging.getLogger(__name__).warning("show_approvals request index not built: repeated ids", exc_info=True)
    except PyMongoError:
        import logging
        logging.getLogger(__name__).warning("show_approvals request index not built; retried next time", exc_info=True)
        return   # a passing error (a timeout): try again on the next request
    _INDEXED.add(key)


async def _earlier(db, horse: Dict[str, Any], actor: Dict[str, Any], request_id: str) -> Optional[Dict[str, Any]]:
    return await db[COLLECTION].find_one({"barn_id": horse.get("barn_id"), "horse_id": horse["id"],
                                          "request_id": request_id, "lessee_user_id": actor.get("id")}, {"_id": 0})


async def request(db, *, actor: Dict[str, Any], horse: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    request_id = body.get("request_id")
    if request_id:
        earlier = await _earlier(db, horse, actor, request_id)
        if earlier:   # a retried request answers with the record it made
            return {"approval": await _view_one(db, earlier), "replayed": True}
    leases = await lessee_leases(db, horse, actor.get("id"))
    if not leases:
        raise HTTPException(403, "Show approval is asked for by the lessee of an active lease on this horse.")
    show = await _show_from(db, horse, body)
    answer = await lease_terms.permits(db, horse_id=horse["id"], person_user_id=actor["id"], use="compete")
    if not answer.get("restricted") or answer.get("allowed"):
        raise HTTPException(409, {"code": "approval_not_needed",
                                  "message": "This lease already lets the lessee take the horse to shows."})
    if answer.get("reason") not in NEEDS_APPROVAL:
        raise HTTPException(409, {"code": answer.get("reason") or "compete_not_allowed",
                                  "message": "This lease does not allow asking to show the horse."})
    lease = next((r for r in leases if r["id"] == answer.get("lease_id")), leases[0])
    today = await _today(db, horse.get("barn_id"))
    if date.fromisoformat(show["ends_on"]) < today:
        raise HTTPException(422, "That show has already ended.")
    lease_end = grants.parse_iso(lease.get("ends_at"))
    if lease_end and date.fromisoformat(show["starts_on"]) >= lease_end.date():
        raise HTTPException(409, {"code": "after_lease_ends", "message": "That show is after the lease ends."})
    stamp = now_utc().isoformat()
    doc = {"id": f"sa_{uuid.uuid4().hex[:24]}", "barn_id": horse.get("barn_id"), "horse_id": horse["id"],
           "lease_id": lease["id"], "lessee_user_id": actor["id"], "show": show,
           "note": _text(body.get("note"), "note", 500), "status": REQUESTED, "request_id": request_id,
           "created_at": stamp, "updated_at": stamp}
    from pymongo.errors import DuplicateKeyError
    await _ensure_index(db)
    try:
        await db[COLLECTION].insert_one(dict(doc))
    except DuplicateKeyError:
        earlier = await _earlier(db, horse, actor, request_id) if request_id else None
        if not earlier:
            raise
        return {"approval": await _view_one(db, earlier), "replayed": True}
    await _audit("requested", actor, doc, starts_on=show["starts_on"], ends_on=show["ends_on"])
    dates = show["starts_on"] if show["starts_on"] == show["ends_on"] else f"{show['starts_on']} to {show['ends_on']}"
    await _owner_notice(db, horse, event="requested", approval_id=doc["id"],
                        title=f"The lessee asks to take {horse.get('name') or 'your horse'} to a show",
                        summary=f"{show['name']}, {dates}. Approve or decline it on the horse's lease.")
    return {"approval": view(doc), "replayed": False}


async def _require_contact(db, actor: Dict[str, Any], kind: str) -> None:
    """The owner's account has the field they chose to share (its value is never copied or returned here)."""
    me = await db.users.find_one({"id": actor.get("id")}, {"_id": 0, kind: 1}) or {}
    if not (isinstance(me.get(kind), str) and me[kind].strip()):
        raise HTTPException(422, {"code": "contact_missing",
                                  "message": f"Your account has no {kind} to share. Choose another or add it first."})


async def _move(db, row: Dict[str, Any], *, frm, to: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    stamp = now_utc().isoformat()
    result = await db[COLLECTION].update_one({"id": row["id"], "status": {"$in": list(frm)}},
                                             {"$set": {"status": to, "updated_at": stamp, **fields}})
    if not getattr(result, "matched_count", 1):
        raise HTTPException(409, {"code": "approval_changed", "message": "This request has changed. Refresh it."})
    return await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})


async def decide(db, *, actor: Dict[str, Any], horse: Dict[str, Any], row: Dict[str, Any], approve: bool,
                 agree_disclosure: Optional[bool] = None, contact_kind: Optional[str] = None,
                 reason: Optional[str] = None) -> Dict[str, Any]:
    if not await grants.acts_as_owner(db, actor, horse):
        raise HTTPException(403, "Only the horse's owner approves taking it to a show.")
    if row.get("status") != REQUESTED:
        raise HTTPException(409, {"code": "not_requested", "message": "Only a request waiting for you is decided."})
    lease = await db[grants.COLLECTION].find_one({"id": row.get("lease_id")}, {"_id": 0})
    if not lease or grants.effective_status(lease) != grants.STATUS_ACTIVE:
        await end_lease_approvals(db, lease_id=row.get("lease_id"))
        raise HTTPException(409, {"code": "lease_ended", "message": "The lease this request was made under has ended."})
    stamp = now_utc().isoformat()
    show = row.get("show") or {}
    if approve:
        if contact_kind not in CONTACT_KINDS:
            raise HTTPException(422, "contact_kind is email, phone or none")
        if contact_kind != "none":
            if agree_disclosure is not True:
                raise HTTPException(422, {"code": "disclosure_not_agreed", "wording": lease_terms.DISCLOSURE_WORDING,
                                          "message": "Sharing a contact needs your agreement that the organizer "
                                                     "receives your name and the contact you choose."})
            await _require_contact(db, actor, contact_kind)
        updated = await _move(db, row, frm=(REQUESTED,), to=APPROVED, fields={
            "decided_at": stamp, "decided_by_user_id": actor.get("id"),
            "disclosure": {"agreed_at": stamp if contact_kind != "none" else None, "agreed_by_user_id": actor.get("id"),
                           "version": lease_terms.DISCLOSURE_VERSION if contact_kind != "none" else None,
                           "contact_kind": contact_kind}})
        title, summary = "The owner approved the show", f"You may take the horse to {show.get('name')}."
    else:
        updated = await _move(db, row, frm=(REQUESTED,), to=DECLINED, fields={
            "decided_at": stamp, "decided_by_user_id": actor.get("id"),
            "decline_reason": _text(reason, "reason", 500)})
        title, summary = "The owner declined the show", f"The owner declined {show.get('name')}."
    await _audit("approved" if approve else "declined", actor, row,
                 **({"contact_kind": contact_kind} if approve else {"reason_given": bool(updated.get("decline_reason"))}))
    await _notice_to(db, horse, [row.get("lessee_user_id")], event="approved" if approve else "declined",
                     approval_id=row["id"], title=title, summary=summary)
    return await _view_one(db, updated)


async def revoke(db, *, actor: Dict[str, Any], horse: Dict[str, Any], row: Dict[str, Any],
                 reason: Optional[str] = None) -> Dict[str, Any]:
    if not await grants.acts_as_owner(db, actor, horse):
        raise HTTPException(403, "Only the horse's owner revokes a show approval.")
    if row.get("status") != APPROVED:
        raise HTTPException(409, {"code": "not_approved", "message": "Only an approved show can be revoked."})
    if date.fromisoformat((row.get("show") or {}).get("ends_on")) < await _today(db, horse.get("barn_id")):
        raise HTTPException(409, {"code": "show_over", "message": "That show is over."})
    updated = await _move(db, row, frm=(APPROVED,), to=REVOKED, fields={
        "ended_at": now_utc().isoformat(), "decline_reason": _text(reason, "reason", 500)})
    await _audit("revoked", actor, row, reason_given=bool(updated.get("decline_reason")))
    await _notice_to(db, horse, [row.get("lessee_user_id")], event="revoked", approval_id=row["id"],
                     title="The owner withdrew a show approval",
                     summary=f"You may no longer take the horse to {(row.get('show') or {}).get('name')}.")
    return view(updated)


async def withdraw(db, *, actor: Dict[str, Any], horse: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    if actor.get("id") != row.get("lessee_user_id"):
        raise HTTPException(403, "Only the lessee who asked withdraws it.")
    if row.get("status") == WITHDRAWN:
        return view(row)
    if row.get("status") not in OPEN:
        raise HTTPException(409, {"code": "not_open", "message": "This request is already closed."})
    updated = await _move(db, row, frm=OPEN, to=WITHDRAWN, fields={"ended_at": now_utc().isoformat()})
    await _audit("withdrawn", actor, row, previous_status=row.get("status"))
    await _owner_notice(db, horse, event="withdrawn", approval_id=row["id"],
                        title=f"A show request for {horse.get('name') or 'your horse'} was withdrawn",
                        summary=f"The lessee withdrew {(row.get('show') or {}).get('name')}.")
    return view(updated)


async def list_for(db, *, actor: Dict[str, Any], horse: Dict[str, Any], owner: bool) -> List[Dict[str, Any]]:
    """The owner and barn management see every request on the horse; a lessee sees their own."""
    query: Dict[str, Any] = {"horse_id": horse["id"], "barn_id": horse.get("barn_id")}
    if not (owner or _manages(actor, horse)):
        query["lessee_user_id"] = actor.get("id")
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(200)
    contacts = await _contacts(db, rows)
    return [view(r, contact=contacts.get(r["id"])) for r in rows]


async def approval_covering(db, *, lease_ids: List[str], person_user_id: str, on_date: Optional[str] = None,
                            event_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The approval that lets this lessee show the horse: one for the same Training event (still a show, not
    cancelled, on the dates approved), or one for an outside show whose dates include ``on_date``. Each approval
    covers its one show. None while the feature is off or nothing covers it."""
    if not enabled() or not lease_ids or not (on_date or event_id):
        return None
    query: Dict[str, Any] = {"lease_id": {"$in": lease_ids}, "lessee_user_id": person_user_id, "status": APPROVED}
    if event_id:
        return await _event_approval(db, query, event_id)
    try:
        day = date.fromisoformat(str(on_date)[:10]).isoformat()
    except (TypeError, ValueError):
        raise ValueError("on_date is a date (YYYY-MM-DD)") from None
    query.update({"show.event_id": None, "show.starts_on": {"$lte": day}, "show.ends_on": {"$gte": day}})
    return await db[COLLECTION].find_one(query, {"_id": 0})


async def _event_approval(db, query: Dict[str, Any], event_id: str) -> Optional[Dict[str, Any]]:
    """The approval for this Training event as it stands now: still a show, not draft or cancelled, and approved for
    its current dates. An approval for the event's earlier dates never answers (a rescheduled show is asked again)."""
    event = await db.training_events.find_one({"id": event_id}, {"_id": 0}) or {}
    if event.get("kind") != "show" or event.get("status") in ("draft", "cancelled") or not event.get("start_date"):
        return None
    starts = str(event["start_date"])[:10]
    ends = str(event.get("end_date") or event["start_date"])[:10]
    return await db[COLLECTION].find_one(
        {**query, "barn_id": event.get("barn_id"), "show.event_id": event_id, "show.starts_on": starts,
         "show.ends_on": ends}, {"_id": 0}, sort=[("decided_at", -1)])


async def organizer_contact_for(db, *, horse_id: str, person_user_id: str, event_id: str) -> Optional[Dict[str, Any]]:
    """For a Training show's staff: the owner's name and chosen contact, when an approval covers this lessee at the
    event as it stands and the owner chose to share one (None otherwise)."""
    row = await _event_approval(db, {"horse_id": horse_id, "lessee_user_id": person_user_id, "status": APPROVED},
                                event_id)
    return (await _contacts(db, [row])).get(row["id"]) if row else None


async def end_lease_approvals(db, *, lease_id: Optional[str], now: Optional[datetime] = None) -> int:
    """A lease that ended closes its open requests and approvals (``lease_ended``). Safe to repeat."""
    if not lease_id:
        return 0
    stamp = (now or now_utc()).isoformat()
    result = await db[COLLECTION].update_many({"lease_id": lease_id, "status": {"$in": list(OPEN)}},
                                              {"$set": {"status": ENDED, "ended_at": stamp, "updated_at": stamp}})
    return int(getattr(result, "modified_count", 0) or 0)
