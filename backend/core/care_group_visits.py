"""Grouped provider visits organised by the barn (FF-10-R004..R006), on top of Providers' visits.

Care's organiser layer: barn management gathers a roster of horses for one provider visit, the horse's owner side
signs its own horse up, and management sends the checked horses to the provider as one visit request. Care writes
only ``care_group_visits``; everything about the visit itself stays Providers' (shared-writer contract with
Providers, 1 Nov 2026: care-group-visits-contract-for-providers-2026-11-01.md in the build notes):

* Sending calls ``core.provider_visit_requests.create`` as the organiser (barn management), so Providers' own checks
  run: a provider grant on every horse, one barn, future timing, a reply date within 30 days, at most 30 horses.
  Each send is one request under the operation id ``cgv-<group visit id>-v<n>``, tagged
  ``source={"kind": "care_group_visit", "id": ...}``; a retry of the same version returns the same request.
* Only checked horses the provider holds a grant on are sent; any other is shown as "the provider has no access to
  this horse" and listed as not sent (Care never asks for access).
* Each send keeps exactly what it sent. A change while the request is open (to the checked horses or a field
  Providers receives) waits until management sends again: version n+1 is made first, so Providers' checks run
  before anything is withdrawn, then the open request is withdrawn (``provider_visit_requests.withdraw``); both are
  recorded. A change, cancel or later send landing while a send is in flight is never lost: the request is recorded
  on the row as it is then, or withdrawn again. Once the provider has planned the visit, changes are the provider's
  alone: Care never writes the visit.
* The outcome is read through ``provider_visit_requests.get`` as the manager acting now (its ``visit_id`` once
  accepted), and the visit's timing through ``provider_visits.for_horse``. Care keeps the visit link on its own row,
  written when management reads the group or the list (the owner side reads the visit through that link).
* A group whose checked horses are all the acting manager's own is refused: Providers would file it as that
  manager's own request (``provider_visit_requests.is_owner_request``), which a group visit is not.
* A late sign-up (after the sign-up deadline) is shown and stays unchecked until management reviews it. Nothing is
  charged, booked or included on its own.
* Preparation is read, never kept here: for each checked horse, the provider's visit-prep list for the visit's day
  (``provider_visit_prep.list_for_horse``), its items, assignees and outcomes, with missing arrangements shown (no
  list, or a task without an assignee or an outcome). Management with ``health:read`` reads it.
* Care's own notices cover only its own steps, in-app only: the sign-up opening, to the owner side of each horse on
  the roster (never a minor; a minor owner's standing guardians), and a late sign-up waiting for review, to the
  barn's management. Every notice about the visit itself comes from Providers. A delivered notice never means the
  provider has accepted.

Behind ``CARE_GROUP_VISITS_ENABLED``; sending also needs Providers' visit requests switched on.
"""
from __future__ import annotations

import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_GROUP_VISITS_ENABLED"
COLLECTION = "care_group_visits"
DRAFT, SENT, CANCELLED = "draft", "sent", "cancelled"
NOTICE_CATEGORY = "care_group_visit"
MAX_HORSES = 30   # provider_visit_requests / provider_visits.MAX_HORSES
SETTLE_GRACE = timedelta(minutes=2)   # a younger reservation may still have Providers' create in flight
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{6,100}$")
EDITABLE = ("provider_user_id", "category", "service", "timing", "location", "signup_deadline", "note")
SENT_FIELDS = ("provider_user_id", "category", "service", "timing", "note")   # what Providers receives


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
    # The owner side's horses are found by owner fields within the barn (_own_horse_ids). An equivalent index under
    # another name, or our name on other options or keys (85, 86), is left as it is: the lookup still works, if
    # without this index for 86.
    from pymongo.errors import OperationFailure
    try:
        await db.horses.create_index([("barn_id", 1), ("owner_id", 1)], name="cgv_horses_barn_owner")
    except OperationFailure as exc:
        if exc.code not in (85, 86):
            raise
        logging.getLogger(__name__).info("horses barn/owner index already present (%s)", exc.code)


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


async def provider_options(db, user: Dict[str, Any], barn_id: str) -> List[Dict[str, Any]]:
    """The providers management can choose for a group visit: every current provider account linked to one of the
    barn's own provider directory entries (``service_providers``), by the very linkage access uses
    (``provider_access.provider_service_provider_ids``: provider_user_id, user_id, linked_user_id or email), so who
    can be picked and who is linked never drift apart (lead, 3 Nov 2026). One option per account. Whether that
    provider can see each horse is shown on the group visit itself (``provider_access``)."""
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    from core.provider_access import is_provider_user, provider_service_provider_ids
    _require_management(user, barn_id)
    rows = await db.service_providers.find({"barn_id": barn_id, "status": {"$ne": "archived"}},
                                           {"_id": 0, "id": 1, "name": 1, "category": 1, "provider_user_id": 1,
                                            "user_id": 1, "linked_user_id": 1, "email": 1}).to_list(500)
    entries = {r["id"]: r for r in rows if r.get("id")}
    ids = sorted({r.get(f) for r in rows for f in ("provider_user_id", "user_id", "linked_user_id")
                  if isinstance(r.get(f), str) and r.get(f)})
    emails = sorted({r["email"] for r in rows if isinstance(r.get("email"), str) and r.get("email")})
    if not ids and not emails:
        return []
    accounts = await db.users.find({"$or": [{"id": {"$in": ids}}, {"email": {"$in": emails}}]},
                                   {**PRINCIPAL_STATUS_PROJECTION, "id": 1, "role": 1, "full_name": 1,
                                    "email": 1, "email_verified": 1}).to_list(500)   # an email-only link needs it
    out = []
    for account in accounts:
        if not account.get("id") or not is_provider_user(account) or not principal_is_current(account):
            continue
        linked = sorted((entries[i] for i in await provider_service_provider_ids(db, account) if i in entries),
                        key=lambda e: (str(e.get("name") or "").lower(), e.get("id")))   # the same name every time
        if linked:
            out.append({"provider_user_id": account["id"], "name": linked[0].get("name") or account.get("full_name"),
                        "category": linked[0].get("category")})
    return sorted(out, key=lambda o: (str(o.get("name") or "").lower(), o["provider_user_id"]))


async def _load(db, barn_id: str, gid: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": gid, "barn_id": barn_id}, {"_id": 0}) if isinstance(gid, str) else None
    if not row:
        raise HTTPException(404, "Group visit not found")
    return row


def _code(exc: HTTPException) -> Optional[str]:
    return exc.detail.get("code") if isinstance(exc.detail, dict) else None


async def _request_state(db, user: Dict[str, Any], row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The live request, read as the manager acting now (Providers' get), or None when there is none. Only Providers'
    "not found" means none; any other refusal is raised, so a send never takes it for "nothing open"."""
    if not row.get("request_id"):
        return None
    from core import provider_visit_requests as pvr
    try:
        return await pvr.get(db, user, row["request_id"])
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise


async def _write(db, row: Dict[str, Any], update: Dict[str, Any], change: Dict[str, Any],
                 also: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A compare-and-set on the row's version; every change is kept with its before and after."""
    result = await db[COLLECTION].update_one(
        {"id": row["id"], "version": row["version"], **(also or {})},
        {"$set": {**update, "version": row["version"] + 1}, "$push": {"history": change}})
    if result.matched_count != 1:
        raise _bad("The group visit changed meanwhile; reload it.", 409, "group_visit_changed")
    return await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})


def _checked(row: Dict[str, Any]) -> List[str]:
    return [r["horse_id"] for r in sorted(row.get("roster") or [], key=lambda r: (r.get("order") or 1000))
            if r.get("checked")]


def _snapshot(row: Dict[str, Any]) -> Dict[str, Any]:
    """What a send is made of: the checked horses and the fields Providers receives (location, the sign-up deadline
    and each horse's need stay Care's and are never sent)."""
    return {"checked": sorted(_checked(row)), "fields": {f: row.get(f) for f in SENT_FIELDS}}


def _last_sent(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    requests = row.get("requests") or []
    return requests[-1] if requests else None


def _resend_needed(row: Dict[str, Any]) -> bool:
    """Whether the row now differs from what was last sent: compared with the send itself, so a change made while a
    send was in flight is never marked as sent, and undoing a change needs no resend."""
    last = _last_sent(row)
    return row.get("status") == SENT and bool(last) and \
        {"checked": last.get("checked"), "fields": last.get("fields")} != _snapshot(row)


async def _provider_access(db, row: Dict[str, Any], horse_ids: List[str]) -> Dict[str, bool]:
    """Whether the provider holds a grant on each horse (Providers' own check). A horse without one is shown as "the
    provider has no access to this horse" and is never sent; Care never asks for access."""
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    from core.provider_access import is_provider_user, require_provider_horse_access
    pid = row.get("provider_user_id")
    fields = {**PRINCIPAL_STATUS_PROJECTION, "role": 1, "full_name": 1, "barn_id": 1, "email": 1,
              "email_verified": 1}   # provider_grants links a catalogue email only to a proven inbox
    provider = await db.users.find_one({"id": pid}, fields) if isinstance(pid, str) else None
    usable = bool(provider) and principal_is_current(provider) and is_provider_user(provider)
    out: Dict[str, bool] = {}
    for hid in horse_ids:
        out[hid] = False
        if usable:
            try:
                await require_provider_horse_access(db, provider, hid)
                out[hid] = True
            except HTTPException:
                pass
    return out


async def _changeable(db, user: Dict[str, Any], row: Dict[str, Any]) -> None:
    """The roster and the fields may change before sending and while the request is open (the change then waits for
    management to send again). Once the provider has planned the visit, or after cancelling, they are refused:
    rescheduling and cancelling a planned visit are the provider's."""
    if row.get("status") == CANCELLED:
        raise _bad("This group visit was cancelled.", 409, "group_visit_closed")
    if row.get("status") == SENT:
        state = await _request_state(db, user, row)
        if state and state.get("visit_id"):
            raise _bad("The provider has planned this visit; changes are the provider's now.", 409,
                       "group_visit_planned")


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
    await _changeable(db, user, row)
    update = {**changed, "resend_needed": _resend_needed({**row, **changed})}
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
    await _changeable(db, user, row)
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
        if current.get("late"):
            current["review"] = "included" if body["checked"] else "declined"   # checking it is the review
    if "need" in body:
        current["need"] = _text(body.get("need"), "need", 500)
    if "order" in body:
        order = body.get("order")
        if order is not None and (not isinstance(order, int) or isinstance(order, bool) or not 1 <= order <= 999):
            raise _bad("order is a whole number from 1 to 999, or null.")
        current["order"] = order
    update: Dict[str, Any] = {"roster": roster, "resend_needed": _resend_needed({**row, "roster": roster})}
    return {"group_visit": await _write(db, row, update, _change(user, "roster_set", before, dict(current)))}


async def remove_from_roster(db, user: Dict[str, Any], barn_id: str, gid: str, horse_id: str) -> Dict[str, Any]:
    _require_management(user, barn_id)
    row = await _load(db, barn_id, gid)
    await _changeable(db, user, row)
    roster = [dict(r) for r in row.get("roster") or []]
    current = _row_for(roster, horse_id)
    if current is None:
        raise HTTPException(404, "That horse is not on this group visit.")
    kept = [r for r in roster if r.get("horse_id") != horse_id]
    update: Dict[str, Any] = {"roster": kept, "resend_needed": _resend_needed({**row, "roster": kept})}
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
    if late:
        await _tell_management_late(db, user, saved, horse)
    access = await _provider_access(db, saved, [horse_id])
    return {"group_visit": owner_view(saved, [horse_id], access), "late": late}


async def _take_back(db, user: Dict[str, Any], request_id: str) -> Optional[Dict[str, Any]]:
    """Withdraw a request a send made that no longer stands (Providers' withdraw). Returns None once it is withdrawn
    or closed; when the provider planned it first, returns Providers' view of it (with its visit), never claiming a
    withdrawal that did not happen."""
    from core import provider_visit_requests as pvr
    try:
        await pvr.withdraw(db, user, request_id)
        return None
    except HTTPException:
        state = await _request_state(db, user, {"request_id": request_id})
        if state and state.get("visit_id"):
            return state
        logging.getLogger(__name__).warning("Group visit request %s was closed before it could be withdrawn",
                                            request_id)
        return None


async def _note(db, user: Dict[str, Any], gid: str, action: str, after: Dict[str, Any]) -> None:
    await db[COLLECTION].update_one({"id": gid}, {"$inc": {"version": 1},
                                                  "$push": {"history": _change(user, action, None, after)}})


async def _clear_pending(db, gid: str, n: int, *, bump: bool = True) -> None:
    """Clear a send's reservation. The version moves, so a write built on the row from before the clear loses its
    compare-and-set; only a send clearing its own refused create (nothing was made) leaves it, so an edit made
    next by the same person still holds."""
    await db[COLLECTION].update_one({"id": gid, "pending_send.version": n},
                                    {"$set": {"pending_send": None}, **({"$inc": {"version": 1}} if bump else {})})


async def _note_request(db, gid: str, n: int, request_id: str) -> bool:
    """Keep the made request's id on the reservation at once, so finishing it later reads it back by id. False when
    the reservation is no longer this send's (someone settled or replaced it meanwhile)."""
    result = await db[COLLECTION].update_one({"id": gid, "pending_send.version": n},
                                             {"$set": {"pending_send.request_id": request_id}})
    return result.matched_count == 1


def _check_respond_by(value: Any, max_days: int) -> None:
    """Providers' rule for a reply date (a time with an offset, from now to ``max_days`` away), checked before a
    send is reserved, so a reservation never waits on a date Providers would refuse."""
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    now = _now()
    if not parsed or parsed.tzinfo is None or parsed <= now or parsed > now + timedelta(days=max_days):
        raise _bad(f"respond_by is a time with an offset, from now to {max_days} days away.")


def _used_up(made: Dict[str, Any]) -> bool:
    """A request that is neither open nor planned (withdrawn, declined, past its reply date): nothing to record."""
    return made.get("status") != "open" and not made.get("visit_id")


def _planned_meanwhile() -> HTTPException:
    return _bad("The provider has planned this visit already; changes are the provider's now.", 409,
                "group_visit_planned")


async def _keep_planned(db, user: Dict[str, Any], fresh: Dict[str, Any], request_id: str, n: int,
                        entry: Dict[str, Any], state: Dict[str, Any], *, withdrawn: Optional[str] = None) -> bool:
    """The provider planned a request before Care could withdraw it: the visit is real, so the group records the
    request and the visit (and says so in its history) rather than claiming a withdrawal. Written only while the
    group still holds the request and status it was read with and links no visit: only recording a send (or a
    cancel) changes those, so a roster edit or a sign-up never blocks it, and another send's request is never
    dropped (False: read it again).
    ``withdrawn``, the request this keeps over, is marked right after."""
    requests = list(fresh.get("requests") or [])
    after = {**fresh, "status": SENT, "requests": requests + [entry]}
    push: Dict[str, Any] = {"history": _change(user, "planned_before_withdraw", {"status": fresh.get("status")},
                                               {"request_id": request_id, "visit_id": state["visit_id"],
                                                "withdrew": withdrawn})}
    if not any(r.get("request_id") == request_id for r in requests):
        push["requests"] = entry
    result = await db[COLLECTION].update_one(   # the status too, so the history names the status it overwrote
        {"id": fresh["id"], "request_id": fresh.get("request_id"), "visit_id": None, "status": fresh.get("status")},
        {"$set": {"status": SENT, "send_version": n, "request_id": request_id, "visit_id": state["visit_id"],
                  "resend_needed": False, "held_changes_not_sent": _resend_needed(after)},
         "$inc": {"version": 1}, "$push": push})
    if result.matched_count != 1:
        return False
    # Held changes are judged against the row as stored now (an edit may have landed after it was read); once the
    # visit is kept the roster and fields are frozen, so one read settles it.
    kept = await db[COLLECTION].find_one({"id": fresh["id"]}, {"_id": 0})
    held = {"checked": entry.get("checked"), "fields": entry.get("fields")} != _snapshot(kept)
    await db[COLLECTION].update_one({"id": fresh["id"], "request_id": request_id, "visit_id": state["visit_id"]},
                                    {"$set": {"held_changes_not_sent": held}})
    await _mark_withdrawn(db, fresh["id"], withdrawn, _now().isoformat())
    # Only this send's own reservation is cleared: another send's stays, so it finds this visit and backs off.
    await _clear_pending(db, fresh["id"], n)
    return True


async def _take_back_own(db, user: Dict[str, Any], barn_id: str, gid: str, request_id: str, n: int,
                         entry: Dict[str, Any], *, other_planned: Optional[Dict[str, Any]] = None) -> None:
    """Take back the request this send made, then refuse the send. When the provider planned it in the moment before
    the withdraw, its visit stands: it is kept on the group (``_keep_planned``, written while the group still holds
    the request it was read with, read again until it holds) unless another request of this group is planned too
    (``other_planned``, or the group's own request found planned); one group cannot hold both, so the second visit
    is written to the history for management to take up with the provider. A request another send recorded
    meanwhile that is still open is withdrawn first and marked right after the keep."""
    planned = await _take_back(db, user, request_id)
    if planned and not other_planned:
        for _ in range(5):
            fresh = await _load(db, barn_id, gid)
            if fresh.get("request_id") == request_id and fresh.get("visit_id"):   # kept already (by whoever finished)
                await _clear_pending(db, gid, n)
                raise _planned_meanwhile()
            current = fresh.get("request_id")
            withdrawn = None
            if current and current != request_id:   # another send recorded its request meanwhile
                theirs = await _take_back(db, user, current)
                if theirs is not None:   # planned too: the group keeps the first, this one is named in its history
                    other_planned = theirs
                    break
                withdrawn = current
            if await _keep_planned(db, user, fresh, request_id, n, {**entry, "request_id": request_id}, planned,
                                   withdrawn=withdrawn):
                raise _planned_meanwhile()
        else:   # other sends kept recording: the visit is named in the history rather than written over theirs
            await _clear_pending(db, gid, n)
            await _note(db, user, gid, "planned_not_recorded", {"request_id": request_id,
                                                                 "visit_id": planned.get("visit_id")})
            raise _planned_meanwhile()
    await _clear_pending(db, gid, n)
    if planned:
        await _note(db, user, gid, "also_planned", {"request_id": request_id, "visit_id": planned.get("visit_id"),
                                                     "kept_request_id": other_planned.get("id"),
                                                     "kept_visit_id": other_planned.get("visit_id")})
        raise _planned_meanwhile()
    await _note(db, user, gid, "send_taken_back", {"request_id": request_id, "version": n})


async def _withdraw_earlier(db, user: Dict[str, Any], barn_id: str, gid: str, earlier: Optional[str], made_id: str,
                            n: int, entry: Dict[str, Any]) -> Optional[str]:
    """After the next version is made, withdraw the earlier open request. If the provider planned the earlier one
    meanwhile, the new one is taken back and the send is refused as planned."""
    from core import provider_visit_requests as pvr
    if not earlier or earlier == made_id:
        return None
    try:
        await pvr.withdraw(db, user, earlier)
        return earlier
    except HTTPException:
        state = await _request_state(db, user, {"request_id": earlier})
        if state and state.get("visit_id"):
            await _take_back_own(db, user, barn_id, gid, made_id, n, entry, other_planned=state)
            raise _planned_meanwhile()
        # withdrawn by another sender of this same send, or closed on its own (declined, past its reply date)
        return earlier if state and state.get("status") == "withdrawn" else None


async def _settle_pending(db, user: Dict[str, Any], barn_id: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """Finish a send that was reserved but never recorded (a restart, or a send still in flight). The made request
    is read back by its id (Providers' get) or, for a send stopped before its id was kept, found by its operation id
    (Providers' get_by_operation, for any current management of the barn), and kept only when it is this group's
    own (its source names this group visit). It is then recorded like any send, so a cancel that follows withdraws
    it. When the barn holds no request under that operation id, nothing was made and the reservation is cleared; a
    request already withdrawn or closed is used up and cleared too. Only when the lookup cannot run does a send or
    cancel wait (409) until the reply date; after it, the attempt moves to ``unsettled_sends`` for management to
    check with the provider."""
    from core import provider_visit_requests as pvr
    pending = row.get("pending_send")
    if not pending:
        return row
    n = pending["version"]
    if pending.get("request_id"):
        made = await _request_state(db, user, {"request_id": pending["request_id"]})
    else:
        operation_id = (pending.get("request") or {}).get("operation_id")
        try:
            made = await pvr.get_by_operation(db, user, barn_id, operation_id)
        except HTTPException:
            return await _unsettled(db, user, barn_id, row, pending)
        if made and made.get("source") != {"kind": "care_group_visit", "id": row["id"]}:
            made = None   # another request under that id is not this group's send
        if made:
            await _note_request(db, row["id"], n, made["id"])
        elif _recent(pending):   # Providers' create may not have landed yet: never clear it from under the sender
            raise _bad("A send is still being made; try again in a moment.", 409, "group_visit_send_unsettled")
    if not made or _used_up(made):
        await _clear_pending(db, row["id"], n)
        return await _load(db, barn_id, row["id"])
    try:
        withdrew = await _withdraw_earlier(db, user, barn_id, row["id"], pending.get("earlier"), made["id"], n,
                                           {**pending["entry"], "request_id": made["id"]})
        await _record_send(db, user, barn_id, row["id"], row, made["id"], n,
                           {**pending["entry"], "request_id": made["id"]}, withdrew)
    except HTTPException as exc:
        if _code(exc) not in ("group_visit_changed", "group_visit_planned"):
            raise
    return await _load(db, barn_id, row["id"])


def _recent(pending: Dict[str, Any]) -> bool:
    """Whether a reservation is young enough that its create may still be in flight (an unreadable time counts as
    old: a reservation always carries one)."""
    try:
        return _now() - datetime.fromisoformat(pending.get("reserved_at") or "") < SETTLE_GRACE
    except (TypeError, ValueError):
        return False


async def _unsettled(db, user: Dict[str, Any], barn_id: str, row: Dict[str, Any],
                     pending: Dict[str, Any]) -> Dict[str, Any]:
    """The lookup could not run for this person. Until the reply date a request may still be open, so the group
    waits; after it, an open request has lapsed but an accepted one stands, so the attempt is kept on the row for
    management to check with the provider, never silently dropped, and the group carries on."""
    n = pending["version"]
    respond_by = (pending.get("request") or {}).get("respond_by")
    try:
        over = datetime.fromisoformat(respond_by) <= _now()
    except (TypeError, ValueError):
        over = True   # never a valid reply date (checked before reserving), so never made
    if not over:
        raise _bad("A send is still being finished and cannot be confirmed for you now; try again later, or after "
                   "its reply date.", 409, "group_visit_send_unsettled")
    await db[COLLECTION].update_one(
        {"id": row["id"], "pending_send.version": n},
        {"$set": {"pending_send": None},
         "$push": {"unsettled_sends": {"version": n, "operation_id": pending["request"].get("operation_id"),
                                       "horse_ids": pending["request"].get("horse_ids"),
                                       "noted_at": _now().isoformat()},
                   "history": _change(user, "send_unconfirmed", None,
                                      {"version": n, "operation_id": pending["request"].get("operation_id")})}})
    return await _load(db, barn_id, row["id"])


async def send(db, user: Dict[str, Any], barn_id: str, gid: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Send the checked horses the provider holds a grant on as one visit request (Providers' create, as the
    organiser). The send is reserved on the row first (``pending_send``: the exact request), so a send that stops
    part-way is finished by the next send or cancel and a request is never left open and unknown. A changed group
    is the next version: it is made first, so Providers' own checks (reply date, grants, timing) run before
    anything is withdrawn, and only then is the earlier open request withdrawn."""
    from core import provider_visit_requests as pvr
    _require_management(user, barn_id)
    if not pvr.enabled():
        raise _bad("Provider visit requests are not switched on here.", 409, "visit_requests_off")
    row = await _load(db, barn_id, gid)
    if row.get("status") == CANCELLED:
        raise _bad("This group visit was cancelled.", 409, "group_visit_closed")
    row = await _settle_pending(db, user, barn_id, row)
    if row.get("status") == CANCELLED:
        raise _bad("This group visit was cancelled.", 409, "group_visit_closed")
    checked = _checked(row)
    if not checked:
        raise _bad("Check at least one horse to send.")
    if any(r.get("late") and r.get("review") is None for r in row.get("roster") or []):
        raise _bad("Review the late sign-ups first.", 409, "group_visit_late_unreviewed")
    access = await _provider_access(db, row, checked)
    to_send = [h for h in checked if access[h]]
    not_sent = [h for h in checked if not access[h]]
    if not to_send:
        raise _bad("The provider has no access to any checked horse; ask them to request access first.", 409,
                   "group_visit_no_access")
    horses = [await _horse_in_barn(db, barn_id, h) for h in to_send]
    if await pvr.is_owner_request(db, user, horses, barn_id):
        # True whether the sender owns them or is a minor owner's guardian (Providers C20: is_owner_request).
        raise _bad("Every horse in this send is one you decide for as owner or guardian: ask the provider from "
                   "the horse's page instead.", 422, "group_visit_own_horses")
    state = await _request_state(db, user, row)
    if state and state.get("visit_id"):
        raise _planned_meanwhile()
    is_open = bool(state and state.get("status") == "open")
    last = _last_sent(row)
    if is_open and not _resend_needed(row) and last and sorted(last.get("horse_ids") or []) == sorted(to_send):
        n = last["version"]   # the same version again: Providers replays it
    else:   # a number once reserved is never reused: Providers ties an operation id to its content for good
        n = max(row.get("send_version", 0), row.get("op_seq", 0)) + 1
    request = {"horse_ids": to_send, "category": row["category"], "service": row["service"],
               "preferred_timing": row["timing"], "provider_user_id": row["provider_user_id"],
               "respond_by": (body or {}).get("respond_by"), "note": row.get("note"),
               "operation_id": f"cgv-{row['id']}-v{n}", "source": {"kind": "care_group_visit", "id": row["id"]}}
    entry = {"version": n, "request_id": None, "sent_at": _now().isoformat(), "sent_by": user.get("id"),
             "horse_ids": to_send, "not_sent": not_sent, **_snapshot(row)}
    earlier = row["request_id"] if is_open else None
    _check_respond_by((body or {}).get("respond_by"), pvr.MAX_RESPOND_DAYS)   # before anything is reserved
    reserved = await db[COLLECTION].update_one(   # one send at a time; the version edits compare stays put
        {"id": row["id"], "version": row["version"], "pending_send": None},
        {"$set": {"pending_send": {"version": n, "request": request, "entry": entry, "earlier": earlier,
                                   "reserved_at": _now().isoformat()}},
         "$max": {"op_seq": n}})
    if reserved.matched_count != 1:
        raise _bad("The group visit changed meanwhile; reload it.", 409, "group_visit_changed")
    try:
        made = await pvr.create(db, user, request)
    except HTTPException:
        await _clear_pending(db, row["id"], n, bump=False)   # refused before anything was made
        raise
    if not await _note_request(db, row["id"], n, made["id"]):
        settled = await _load(db, barn_id, gid)
        if settled.get("request_id") == made["id"] and settled.get("status") == SENT:   # someone recorded it for us
            return {"group_visit": settled, "request": made, "not_sent": not_sent}
        # The reservation was cleared and replaced while this create was in flight: this request is not the group's,
        # unless the provider planned it in the moment before the withdraw (then it stands and is kept).
        await _take_back_own(db, user, barn_id, gid, made["id"], n, entry)
        raise _bad("The group visit changed meanwhile; this request was withdrawn. Reload it.", 409,
                   "group_visit_changed")
    if _used_up(made):   # finished and taken back meanwhile by someone settling this same send
        await _clear_pending(db, row["id"], n)
        raise _bad("The group visit changed meanwhile; reload it.", 409, "group_visit_changed")
    withdrew = await _withdraw_earlier(db, user, barn_id, row["id"], earlier, made["id"], n,
                                       {**entry, "request_id": made["id"]})
    saved = await _record_send(db, user, barn_id, gid, row, made["id"], n, {**entry, "request_id": made["id"]},
                               withdrew)
    return {"group_visit": saved, "request": made, "not_sent": not_sent}


async def _mark_withdrawn(db, gid: str, withdrew: Optional[str], at: str) -> None:
    if withdrew:
        await db[COLLECTION].update_one(
            {"id": gid, "requests": {"$elemMatch": {"request_id": withdrew, "withdrawn_at": {"$exists": False}}}},
            {"$set": {"requests.$.withdrawn_at": at}})


async def _record_send(db, user: Dict[str, Any], barn_id: str, gid: str, row: Dict[str, Any], request_id: str,
                       n: int, entry: Dict[str, Any], withdrew: Optional[str]) -> Dict[str, Any]:
    """Record a request Providers has made, on the row as it is now. A change that landed while it was being made
    stays and marks the group for a resend; a cancel or a later send that landed meanwhile wins, and this request is
    withdrawn again (or, if the provider planned it first, kept with its visit). The request is never left
    unrecorded and open: when the row keeps changing, it is withdrawn too."""
    for _ in range(5):
        fresh = await _load(db, barn_id, gid)
        if fresh.get("status") == SENT and fresh.get("request_id") == request_id:   # recorded already
            await _mark_withdrawn(db, gid, withdrew, entry["sent_at"])
            await _clear_pending(db, gid, n)
            return await _load(db, barn_id, gid)
        if fresh.get("visit_id") and fresh.get("request_id") not in (None, request_id):
            # a planned visit of another request is the group's: this request is taken back, never recorded over it
            other = await _request_state(db, user, {"request_id": fresh["request_id"]}) \
                or {"id": fresh["request_id"], "visit_id": fresh["visit_id"]}
            await _take_back_own(db, user, barn_id, gid, request_id, n, entry, other_planned=other)
            raise _planned_meanwhile()
        if fresh.get("status") == CANCELLED or fresh.get("send_version", 0) > n:
            break
        superseded = fresh.get("request_id") if fresh.get("request_id") not in (None, request_id, withdrew) \
            and fresh.get("send_version", 0) < n else None
        if superseded:   # an older version recorded meanwhile: never left open behind this one
            older = await _take_back(db, user, superseded)
            if older is not None:   # the provider planned that one: it stands, and this one is taken back
                await _take_back_own(db, user, barn_id, gid, request_id, n, entry, other_planned=older)
                raise _planned_meanwhile()
            withdrew = withdrew or superseded
        requests = [dict(r) for r in fresh.get("requests") or []]
        for r in requests:
            if r.get("request_id") in (withdrew, superseded) and r.get("request_id"):
                r.setdefault("withdrawn_at", entry["sent_at"])
        requests.append(entry)
        after = {**fresh, "status": SENT, "requests": requests}
        try:
            return await _write(db, fresh, {"status": SENT, "send_version": n, "request_id": request_id,
                                            "requests": requests, "resend_needed": _resend_needed(after),
                                            "pending_send": None},
                                _change(user, "sent", {"request_id": row.get("request_id"),
                                                       "version": row.get("send_version")},
                                        {"request_id": request_id, "version": n, "horse_ids": entry["horse_ids"],
                                         "not_sent": entry["not_sent"], "withdrew": withdrew}))
        except HTTPException as exc:
            if _code(exc) != "group_visit_changed":
                raise
    await _take_back_own(db, user, barn_id, gid, request_id, n, entry)
    raise _bad("The group visit was cancelled, sent again or kept changing meanwhile; this request was withdrawn.",
               409, "group_visit_changed")


async def cancel(db, user: Dict[str, Any], barn_id: str, gid: str, reason: Any) -> Dict[str, Any]:
    """Management cancels the group visit; an open request is withdrawn, including one a send left part-way. A
    planned visit is the provider's to cancel, so cancelling here is refused once the provider has planned it. The
    cancel is written over the version it inspected, so a send landing meanwhile is seen and withdrawn too."""
    from core import provider_visit_requests as pvr
    _require_management(user, barn_id)
    why = _text(reason, "reason", 500)
    withdrew: List[str] = []
    for _ in range(5):
        row = await _load(db, barn_id, gid)
        if row.get("status") == CANCELLED:
            return {"group_visit": row}
        row = await _settle_pending(db, user, barn_id, row)
        if row.get("status") == CANCELLED:   # another cancel won meanwhile
            return {"group_visit": row}
        state = await _request_state(db, user, row)
        if state and state.get("visit_id"):
            raise _bad("The provider has planned this visit; ask them to cancel it.", 409, "group_visit_planned")
        if state and state.get("status") == "open":
            try:
                await pvr.withdraw(db, user, row["request_id"])
                withdrew.append(row["request_id"])
            except HTTPException:
                again = await _request_state(db, user, row)
                if again and again.get("visit_id"):
                    raise _bad("The provider has planned this visit; ask them to cancel it.", 409,
                               "group_visit_planned")
        try:
            return {"group_visit": await _write(db, row, {"status": CANCELLED, "cancel_reason": why},
                                                _change(user, "cancelled", {"status": row.get("status")},
                                                        {"status": CANCELLED, "reason": why,
                                                         "withdrew": withdrew or None}),
                                                also={"pending_send": None})}
        except HTTPException as exc:
            if _code(exc) != "group_visit_changed":
                raise
    raise _bad("The group visit kept changing; reload it.", 409, "group_visit_changed")


async def _visit_timing(db, horse: Dict[str, Any], visit_id: Optional[str], *, owner: bool,
                        request_ids: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """The visit's timing and state, from Providers' view of the horse: the visit with this id, or the one planned
    by one of this group's requests (``request_id`` on the row, set by Providers only for the horse the request
    named). The request id is matched here and never passed on."""
    from core import provider_visits as pv
    visits = await pv.for_horse(db, horse, owner=owner, provider_words=False)
    found = next((v for v in visits if visit_id and v.get("id") == visit_id), None) \
        or next((v for v in visits if request_ids and v.get("request_id") in request_ids), None)   # the linked one first
    return {k: found.get(k) for k in ("id", "timing", "state", "missed", "timing_history") if k in found} \
        if found else None


async def _link_visit(db, row: Dict[str, Any], visit_id: str) -> bool:
    """Keep the visit the provider planned on Care's own row (once, with a history entry), so the owner side can
    read it through Providers' owner view of the horse. Changes held for a resend can no longer be sent: they move
    to ``held_changes_not_sent`` in the same write."""
    change = {"at": _now().isoformat(), "by": None, "action": "visit_planned", "before": None,
              "after": {"request_id": row.get("request_id"), "visit_id": visit_id}}
    result = await db[COLLECTION].update_one(
        {"id": row["id"], "request_id": row.get("request_id"), "visit_id": None},
        [{"$set": {"visit_id": {"$literal": visit_id},
                   "held_changes_not_sent": {"$ifNull": ["$resend_needed", False]},
                   "resend_needed": False, "version": {"$add": ["$version", 1]},
                   "history": {"$concatArrays": [{"$ifNull": ["$history", []]}, [{"$literal": change}]]}}}])
    return result.modified_count == 1


async def _note_closed(db, row: Dict[str, Any], state: Optional[Dict[str, Any]]) -> None:
    """Remember that the current request was declined or withdrawn: stored, final, so the management list stops
    reading it from Providers (bookkeeping; no version change). "expired" is not stored by Providers (it is worked
    out from the reply date, and an accept begun before it can still land), so it is read again."""
    if row.get("request_id") and state and state.get("status") in ("declined", "withdrawn") \
            and not state.get("visit_id") \
            and (row.get("request_closed") or {}).get("request_id") != row["request_id"]:
        await db[COLLECTION].update_one({"id": row["id"], "request_id": row["request_id"]},
                                        {"$set": {"request_closed": {"request_id": row["request_id"],
                                                                     "status": state.get("status")}}})


def _sent_ids(row: Dict[str, Any]) -> List[str]:
    last = _last_sent(row)
    return list(last.get("horse_ids") or []) if last and row.get("status") == SENT else []


def _linked(row: Dict[str, Any], visit_id: str) -> Dict[str, Any]:
    return {"visit_id": visit_id, "version": row["version"] + 1, "resend_needed": False,
            "held_changes_not_sent": bool(row.get("resend_needed"))}


async def management_view(db, user: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in row.items() if k != "create_request_id"}
    state = await _request_state(db, user, row)
    out["request"] = state
    out["visit"] = None
    planned = bool(state and state.get("visit_id"))
    if planned and row.get("visit_id") != state["visit_id"] and await _link_visit(db, row, state["visit_id"]):
        out.update(_linked(row, state["visit_id"]))
    await _note_closed(db, row, state)
    access = await _provider_access(db, row, [r["horse_id"] for r in row.get("roster") or []])
    sent = _sent_ids(row)
    out["roster"] = [{**r, "provider_access": access.get(r["horse_id"], False), "on_request": r["horse_id"] in sent}
                     for r in row.get("roster") or []]
    if planned:
        first = sent[0] if sent else None
        horse = await db.horses.find_one({"id": first, "barn_id": row["barn_id"]}, {"_id": 0}) if first else None
        out["visit"] = await _visit_timing(db, horse, state["visit_id"], owner=False) if horse else None
    elif row.get("status") == SENT and sorted(h for h in _checked(row) if access.get(h)) != sorted(sent):
        out["resend_needed"] = True   # a grant given or taken since the send changes who would go
    return out


def owner_view(row: Dict[str, Any], horse_ids: List[str], access: Optional[Dict[str, bool]] = None) -> Dict[str, Any]:
    """The owner side sees its own horses' rows and the visit's arrangements, nothing about other horses. Each row
    says whether that horse is on the request as sent and whether the provider can see it."""
    keep = ("id", "category", "service", "timing", "location", "signup_deadline", "status", "provider_user_id")
    out = {k: row.get(k) for k in keep}
    sent = _sent_ids(row)
    out["roster"] = [{**{k: r.get(k) for k in ("horse_id", "checked", "need", "late", "review")},
                      "on_request": r.get("horse_id") in sent,
                      "provider_access": (access or {}).get(r.get("horse_id"))}
                     for r in row.get("roster") or [] if r.get("horse_id") in horse_ids]
    closed = row.get("request_closed") or {}
    # A declined or withdrawn request is said plainly; "on the request" alone would read as still asked for. Known
    # once management has read the group or the list (Care reads the request as the barn's management, never as the
    # owner side); until then the owner side reads it as still asked for.
    out["request_closed"] = closed.get("status") if closed.get("request_id") == row.get("request_id") else None
    return out


async def _own_horse_ids(db, user: Dict[str, Any], barn_id: str) -> List[str]:
    """The barn's horses this person is on the owner side of, found from the person: horses naming them or an owner
    record linking them, and a minor owner's horses through a standing guardian link (guardian_horse_ids), each
    confirmed by Care's owner-side rule. Never a scan of every horse in the barn."""
    from core import care_item_instructions as cii
    from core import leasee_grants as owners
    uid = user.get("id")
    if not uid or not barn_id:
        return []
    records = [r["id"] for r in await db.owners.find(
        {"$or": [{f: uid} for f in ("user_id", "owner_user_id", "account_user_id", "linked_user_id", "user_ids")]},
        {"_id": 0, "id": 1}).to_list(1000) if r.get("id")]
    named = [uid, *records]
    candidates = await db.horses.find(
        {"barn_id": barn_id, "$or": [{f: {"$in": named}} for f in (*owners.OWNER_FIELDS, *owners.OWNER_LIST_FIELDS)]},
        {"_id": 0}).to_list(1000)
    mine = {h["id"] for h in candidates if await cii.speaks_for_horse(db, user, h, barn_id)}
    mine |= set(await cii.guardian_horse_ids(db, user, barn_id))
    return sorted(mine)


async def _own_on_roster(db, user: Dict[str, Any], barn_id: str, row: Dict[str, Any]) -> List[str]:
    from core import care_item_instructions as cii
    ids = [r["horse_id"] for r in row.get("roster") or []]
    horses = await db.horses.find({"id": {"$in": ids}, "barn_id": barn_id}, {"_id": 0}).to_list(MAX_HORSES)
    return [h["id"] for h in horses if await cii.speaks_for_horse(db, user, h, barn_id)]


async def _visit_for_owner(db, row: Dict[str, Any], mine: List[str]) -> Optional[Dict[str, Any]]:
    """For the owner side, the planned visit's timing for one of their horses on it (Providers' owner view of the
    horse): the visit planned by this group's request, which Providers names on the horse's visit, so the owner
    sees it as soon as the provider plans it (no management read is needed); the link Care keeps is used too."""
    if row.get("status") != SENT:
        return None
    request_ids = [r["request_id"] for r in row.get("requests") or [] if r.get("request_id")]
    on_it = [h for h in _sent_ids(row) if h in mine]
    horse = await db.horses.find_one({"id": on_it[0], "barn_id": row["barn_id"]}, {"_id": 0}) if on_it else None
    if not horse or not (request_ids or row.get("visit_id")):
        return None
    return await _visit_timing(db, horse, row.get("visit_id"), owner=True, request_ids=request_ids)


async def get(db, user: Dict[str, Any], barn_id: str, gid: str) -> Dict[str, Any]:
    """Management: the whole group. The owner side: a group one of its horses is on, or one still taking sign-ups
    when it is the owner side of a horse in the barn (as the list shows them); 404 otherwise."""
    row = await _load(db, barn_id, gid)
    if _is_management(user, barn_id):
        return await management_view(db, user, row)
    mine = await _own_on_roster(db, user, barn_id, row)
    own = await _own_horse_ids(db, user, barn_id) if row.get("status") == DRAFT else []
    # A minor reads its own horses but never signs up (sign_up's _require_owner_side): nothing is offered.
    from core import care_item_instructions as cii
    minor = bool(own) and await cii.stopped_as_a_minor(db, user, barn_id)
    if not mine and not own:
        raise HTTPException(404, "Group visit not found")
    out = owner_view(row, mine, await _provider_access(db, row, mine))
    out["visit"] = await _visit_for_owner(db, row, mine)
    # Names for the owner side's own horses, and the horses it may still sign up (its own, not yet on the roster):
    # the page never lists anyone else's horse.
    on_roster = {r["horse_id"] for r in row.get("roster") or []}
    horses = await db.horses.find({"id": {"$in": sorted(set(mine) | set(own))}, "barn_id": barn_id},
                                  {"_id": 0, "id": 1, "name": 1, "lifecycle_state": 1}).to_list(1000)
    names = {h["id"]: h.get("name") for h in horses}
    merged = {h["id"] for h in horses if h.get("lifecycle_state") == "merged"}   # FF-06-R005: named, never offered
    for r in out["roster"]:
        r["horse_name"] = names.get(r["horse_id"])
    out["sign_up_horses"] = [] if minor else [{"horse_id": h, "name": names.get(h)} for h in own
                                              if h not in on_roster and h not in merged]
    return out


async def list_for(db, user: Dict[str, Any], barn_id: str) -> List[Dict[str, Any]]:
    """Management: every group visit in the barn (keeping the visit link for any the provider has planned since).
    The owner side: open ones (still taking sign-ups) and any its horses are on, shown as the owner view."""
    if _is_management(user, barn_id):
        rows = await db[COLLECTION].find({"barn_id": barn_id}, {"_id": 0, "create_request_id": 0}) \
            .sort("created_at", -1).to_list(200)
        for row in rows:
            closed = (row.get("request_closed") or {}).get("request_id") == row.get("request_id")
            if row.get("status") == SENT and row.get("request_id") and not row.get("visit_id") and not closed:
                state = await _request_state(db, user, row)
                if state and state.get("visit_id") and await _link_visit(db, row, state["visit_id"]):
                    row.update(_linked(row, state["visit_id"]))
                await _note_closed(db, row, state)
        return rows
    mine = await _own_horse_ids(db, user, barn_id)
    if not mine:
        return []
    rows = await db[COLLECTION].find({"barn_id": barn_id, "$or": [{"status": DRAFT}, {"roster.horse_id": {"$in": mine}}]},
                                     {"_id": 0}).sort("created_at", -1).to_list(200)
    return [owner_view(r, mine) for r in rows if r.get("status") != CANCELLED or
            any(x.get("horse_id") in mine for x in r.get("roster") or [])]


# ---------------- preparation (FF-10-R005): read only ----------------

async def _local_day(db, timing: Optional[Dict[str, Any]], barn_id: str) -> Optional[str]:
    """The barn-local date a timing falls on: the day itself, or the day an exact time or a window starts."""
    from core.barn_clock import barn_zone
    timing = timing or {}
    if timing.get("mode") == "day":
        return timing.get("day")
    start = timing.get("at") if timing.get("mode") == "exact" else timing.get("window_start")
    try:
        return datetime.fromisoformat(start).astimezone(await barn_zone(db, barn_id)).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def _prep_view(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Items, assignees and outcomes only: never a performer's note or the history of an answer."""
    return {"id": entry.get("id"), "day": entry.get("day"), "template_name": entry.get("template_name"),
            "tasks": [{k: t.get(k) for k in ("key", "label", "assignee_user_id", "outcome", "recorded_at")}
                      for t in entry.get("tasks") or []],
            "readiness": [{k: r.get(k) for k in ("key", "label", "answer")} for r in entry.get("readiness") or []],
            "reminders": [{k: r.get(k) for k in ("key", "label")} for r in entry.get("reminders") or []]}


async def prep(db, user: Dict[str, Any], barn_id: str, gid: str) -> Dict[str, Any]:
    """For each checked horse, the provider's visit-prep list for the visit's day (the planned visit's day once the
    provider has planned it), read through Providers' ``list_for_horse``, with what is missing: no list, or a task
    without an assignee or an outcome. Management with ``health:read`` in the barn; nothing here records on a list."""
    from core import provider_visit_prep as pvp
    from core.permissions import has_capability
    _require_management(user, barn_id)
    if not has_capability(user, "health:read"):
        raise HTTPException(403, "Reading visit preparation needs health:read.")
    row = await _load(db, barn_id, gid)
    state = await _request_state(db, user, row)
    if state and state.get("visit_id") and row.get("visit_id") != state["visit_id"]:
        await _link_visit(db, row, state["visit_id"])
        row = {**row, "visit_id": state["visit_id"]}
    timing = row.get("timing")
    if row.get("visit_id"):
        first = next(iter(_sent_ids(row)), None)
        horse = await db.horses.find_one({"id": first, "barn_id": barn_id}, {"_id": 0}) if first else None
        visit = await _visit_timing(db, horse, row["visit_id"], owner=False) if horse else None
        timing = (visit or {}).get("timing") or timing
    day = await _local_day(db, timing, barn_id)
    available = pvp.enabled()
    ids = _checked(row)
    horses = {h["id"]: h for h in await db.horses.find({"id": {"$in": ids}, "barn_id": barn_id},
                                                       {"_id": 0}).to_list(MAX_HORSES)}
    out = []
    for hid in ids:
        horse = horses.get(hid)
        if not horse:
            continue
        lists: List[Dict[str, Any]] = []
        missing: List[Dict[str, Any]] = []
        if available and day:
            lists = [_prep_view(e) for e in await pvp.list_for_horse(db, horse)
                     if e.get("day") == day and (e.get("professional") or {}).get("user_id") == row["provider_user_id"]]
            if not lists:
                missing.append({"kind": "no_list"})
            for entry in lists:
                for task in entry["tasks"]:
                    if not task.get("assignee_user_id") or not task.get("outcome"):
                        missing.append({"kind": "task_unassigned" if not task.get("assignee_user_id") else "task_open",
                                        "list_id": entry["id"], "key": task["key"], "label": task["label"]})
        out.append({"horse_id": hid, "horse_name": horse.get("name"), "lists": lists, "missing": missing})
    return {"group_visit_id": gid, "day": day, "prep_available": available, "horses": out}


# ---------------- Care's own notices (FF-10-R006): in-app only ----------------

async def _notify(db, row: Dict[str, Any], event: str, horse: Dict[str, Any], recipients: List[str], title: str,
                  summary: str, link: str) -> int:
    """One in-app notice per recipient, horse and event on this group visit (a retry writes nothing new). Never
    raises: the step it describes already stands."""
    from pymongo.errors import DuplicateKeyError
    written = 0
    try:
        stamp = _now().isoformat()
        for uid in recipients:
            nid = "ntf_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{row['id']}|{event}|{horse['id']}|{uid}").hex
            try:
                from core import in_app_notices  # C47: the one in-app notice writer (call time)
                await in_app_notices.insert_one(db, {
                    "_id": nid, "id": nid, "user_id": uid, "event_id": row["id"],
                    "event_type": f"{NOTICE_CATEGORY}.{event}", "category": NOTICE_CATEGORY,
                    "title": title[:200], "summary": summary[:200], "link": link, "link_label": "Open group visit",
                    "task_id": None, "subject_horse_ids": [horse["id"]], "occurred_at": stamp, "read_at": None,
                    "created_at": stamp})
                written += 1
            except DuplicateKeyError:
                continue   # told already
    except Exception:  # noqa: BLE001 - the step stands; the missing notice is logged
        logging.getLogger(__name__).exception("Group visit notice %s for %s failed", event, row.get("id"))
    return written


async def _provider_name(db, row: Dict[str, Any]) -> str:
    pid = row.get("provider_user_id")
    provider = await db.users.find_one({"id": pid}, {"_id": 0, "full_name": 1}) if isinstance(pid, str) else None
    return (provider or {}).get("full_name") or "the provider"


async def open_sign_up(db, user: Dict[str, Any], barn_id: str, gid: str) -> Dict[str, Any]:
    """Management opens sign-up: the owner side of each horse on the roster is told in-app (a minor owner's standing
    guardians, never the minor; Providers' shared ``deciders`` read). Opening again tells only those not told yet,
    such as the owners of horses added since. No email and no reminder cadence."""
    from core.provider_dormancy import deciders
    _require_management(user, barn_id)
    row = await _load(db, barn_id, gid)
    if row.get("status") != DRAFT:
        raise _bad("Sign-up is closed: the barn has sent this group visit.", 409, "group_visit_signup_closed")
    deadline = row.get("signup_deadline")
    if deadline and datetime.fromisoformat(deadline) <= _now():
        raise _bad("The sign-up deadline has passed; move it or clear it before opening sign-up.", 409,
                   "group_visit_signup_deadline_passed")
    saved = await _write(db, row, {"signup_opened_at": row.get("signup_opened_at") or _now().isoformat()},
                         _change(user, "signup_opened", None, {"horse_ids": [r["horse_id"] for r in row.get("roster") or []]}))
    ids = [r["horse_id"] for r in saved.get("roster") or []]
    horses = await db.horses.find({"id": {"$in": ids}, "barn_id": barn_id}, {"_id": 0}).to_list(MAX_HORSES)
    provider = await _provider_name(db, saved)
    from core.barn_clock import barn_zone
    when = "There is no sign-up deadline."
    if deadline:
        local = datetime.fromisoformat(deadline).astimezone(await barn_zone(db, barn_id))
        clock = f"{local.hour % 12 or 12}:{local.minute:02d} {'pm' if local.hour >= 12 else 'am'}"
        when = f"Sign-up closes {local.strftime('%b')} {local.day}, {clock}."
    told = 0
    for horse in horses:
        people = [uid for uid in (await deciders(db, horse)) if uid != user.get("id")]
        told += await _notify(db, saved, "signup_opened", horse, people,
                              f"Group visit: {saved['service']}",
                              f"{horse.get('name') or 'Your horse'} is on the barn's {saved['category']} visit with "
                              f"{provider}. {when} Add what it needs on the group visit.",
                              f"/owner/group-visits/{saved['id']}")
    return {"group_visit": saved, "told": told}


async def _tell_management_late(db, user: Dict[str, Any], row: Dict[str, Any], horse: Dict[str, Any]) -> int:
    """A late sign-up waits for review: the barn's management is told in-app (not the person who signed up)."""
    from core import barn_scope
    from core.message_recipients import members
    try:
        people = await members(db, row["barn_id"], named_ids=[], care_roles=[])
    except Exception:  # noqa: BLE001 - the sign-up stands; the missing notice is logged
        logging.getLogger(__name__).exception("Group visit late notice recipients for %s failed", row.get("id"))
        return 0
    recipients = [uid for uid, person in people.items()
                  if uid != user.get("id") and barn_scope.is_barn_management(person)]
    return await _notify(db, row, "late_signup", horse, recipients,
                         f"Late sign-up: {row['service']}",
                         f"{horse.get('name') or 'A horse'} was signed up after the deadline. It stays off the visit "
                         f"until you review it.", f"/care/group-visits/{row['id']}")
