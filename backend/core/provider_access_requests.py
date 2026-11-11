"""Providers 5b (founder 20d, 20e, 20f; founder 19f through the lead, 11 Nov 2026): a provider asks for more time.

A provider whose FD-27 provider access to a horse is active and has an end date asks the owner side for a later end
date. Only a later end date: care areas were dropped for good (19f, "providers need whole photo"), and nothing about who
owns the horse is requestable (20d).

- **The owner side decides**, as for extending (``decides_as_owner``): an owner, or a minor owner's guardian with the
  say, never someone the owner removed. Barn management can't widen an owner's grant.
- **Approving is extending.** The owner reviews and confirms the extension exactly as in 5a, with the date the provider
  asked for filled in, and ``horse_ledger_grants.extend`` answers every open request on that access
  (``answer_with_extension``). Any extension of that access while a request is open answers it, recording the date given.
- **A decline** may carry an explanation, which is sent to the provider; the screen says so. Who declined is never shown.
- **One open request per provider per horse** (a unique key, ``open_key``).
- **After a decline** the provider may ask again only after their next completed visit with the horse, in person or
  virtual (20f; ``provider_visits.completed_visit_since``). A decline by the owners before the horse's latest ownership
  change holds nothing back from the new owners, as a request made of them lapses.
- **A request that no longer applies** (the access ended, was revoked or held after a sale, or already lasts as long as
  asked) reads ``lapsed`` and can't be declined or approved; the provider's next request closes it.

Behind ``PROVIDER_FEATURES=provider_access_requests`` together with ``grant_extension``, since approving is extending.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import horse_ledger_grants as hlg
from core import provider_features

COLLECTION = "provider_access_requests"
FEATURE = "provider_access_requests"
OPEN, EXTENDED, DECLINED, WITHDRAWN, LAPSED = "open", "extended", "declined", "withdrawn", "lapsed"
NOTE_LIMIT = 500
EXPLANATION_LIMIT = 500
PROVIDER_LINK = "/service-provider/horses"
ALREADY_OPEN = ("You already asked for more time with this horse. Withdraw that request to ask for a different date.")


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env) and hlg.extend_enabled(env)


def _stamp(current: datetime) -> str:
    """As provider recommendations stamp a decision, so 20f's visit rule compares like with like."""
    return current.astimezone(timezone.utc).isoformat()


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("id", unique=True, name="provider_access_requests_id")
    await db[COLLECTION].create_index("open_key", unique=True, name="provider_access_requests_one_open",
                                      partialFilterExpression={"open_key": {"$type": "string"}})
    await db[COLLECTION].create_index([("provider_user_id", 1), ("created_at", -1)], name="provider_access_requests_mine")
    await db[COLLECTION].create_index([("horse_id", 1), ("status", 1)], name="provider_access_requests_by_horse")
    # every extension of a grant looks for its open requests (answer_with_extension)
    await db[COLLECTION].create_index([("grant_id", 1), ("status", 1)], name="provider_access_requests_by_grant")


def _text(value: Any, field: str, limit: int) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return value.strip()


def owners_changed(row: Dict[str, Any], horse: Optional[Dict[str, Any]]) -> bool:
    """The horse changed owners at or after the request was made: it asked the owners before (as provider
    recommendations read an owner side's decision, core/provider_recommendations.current_decision)."""
    changed = hlg.parse_iso((horse or {}).get("ownership_transfer_last_at"))
    asked = hlg.parse_iso(row.get("created_at"))
    return bool(changed and (asked is None or asked <= changed))


def applies(row: Dict[str, Any], grant: Optional[Dict[str, Any]], now: datetime,
            horse: Optional[Dict[str, Any]] = None) -> bool:
    """An open request still asks for something: its access is active provider access with an end date, the date
    asked for is later than that end and than now, and the horse has the owners it was asked of. A sale holds the
    grant; one the new owner keeps is active again, but the request was made of the owners before and lapses."""
    if row.get("status") != OPEN or not grant or not hlg.may_extend(grant, now) or owners_changed(row, horse):
        return False
    asked, end = hlg.parse_iso(row.get("ends_at")), hlg.parse_iso(grant.get("ends_at"))
    return bool(asked and end and asked > end and asked > now)


def shown_status(row: Dict[str, Any], grant: Optional[Dict[str, Any]], now: datetime,
                 horse: Optional[Dict[str, Any]] = None) -> str:
    return LAPSED if row.get("status") == OPEN and not applies(row, grant, now, horse) else row.get("status")


def provider_view(row: Dict[str, Any], grant: Optional[Dict[str, Any]], now: datetime,
                  horse: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The provider's own request. The owner side's explanation on a decline, never who declined."""
    return {"id": row["id"], "grant_id": row.get("grant_id"), "horse_id": row.get("horse_id"),
            "status": shown_status(row, grant, now, horse), "ends_at": row.get("ends_at"), "note": row.get("note"),
            "asked_at": row.get("created_at"), "decided_at": row.get("decided_at"),
            "explanation": row.get("explanation") if row.get("status") == DECLINED else None,
            "extended_to": row.get("extended_to")}


def owner_view(row: Dict[str, Any], provider: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {"id": row["id"], "grant_id": row.get("grant_id"), "status": row.get("status"), "ends_at": row.get("ends_at"),
            "current_ends_at": row.get("current_ends_at"), "note": row.get("note"), "asked_at": row.get("created_at"),
            "provider": {"full_name": (provider or {}).get("full_name"), "role": (provider or {}).get("role")}}


async def _grant(db, grant_id: Any) -> Optional[Dict[str, Any]]:
    return await db[hlg.COLLECTION].find_one({"id": grant_id, "grant_type": hlg.GRANT_TYPE}, {"_id": 0})


async def _holding_decline(db, user: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """When the latest decline that still holds the provider back was made: one by the horse's owners now. A decline
    by the owners before a sale asked nothing of the new owners (as a request made of them lapses), so it holds
    nothing back. None when no decline holds."""
    rows = await db[COLLECTION].find({"provider_user_id": user.get("id"), "horse_id": horse.get("id"), "status": DECLINED},
                                     {"_id": 0, "decided_at": 1}).sort("decided_at", -1).to_list(1)
    if not rows or not rows[0].get("decided_at"):
        return None
    changed = hlg.parse_iso(horse.get("ownership_transfer_last_at"))
    decided = hlg.parse_iso(rows[0]["decided_at"])
    if changed and (decided is None or decided <= changed):
        return None
    return rows[0]["decided_at"]


async def _declined_since_visit(db, user: Dict[str, Any], horse: Dict[str, Any]) -> None:
    """20f: after a decline, the provider asks again only once they have completed a visit with the horse since."""
    from core.provider_visits import completed_visit_since
    since = await _holding_decline(db, user, horse)
    if not since or await completed_visit_since(db, user.get("id"), horse.get("id"), since):
        return
    raise HTTPException(409, "Your last request for more time with this horse was declined. You can ask again after "
                             "your next completed visit with this horse.")


async def ask(db, user: Dict[str, Any], *, grant_id: Any, ends_at: Any, note: Any = None,
              now: Optional[datetime] = None) -> Dict[str, Any]:
    """The provider asks for a later end date on their own active provider access."""
    current = now or hlg.now_utc()
    grant = await _grant(db, grant_id)
    if not grant or grant.get("grantee_user_id") != user.get("id") or grant.get("category") != hlg.CATEGORY_PROVIDER:
        raise HTTPException(404, "Access not found")
    horse = await db.horses.find_one({"id": grant.get("horse_id")}, {"_id": 0})
    if not horse or not hlg.in_effect(grant, horse, current):
        raise HTTPException(404, "Access not found")
    try:
        new_end = hlg.check_extend(grant, ends_at, current)   # the same rule the owner's extension meets
    except hlg.ShareRefused as exc:
        raise HTTPException(exc.status, exc.detail) from None
    words = _text(note, "note", NOTE_LIMIT)
    await _declined_since_visit(db, user, horse)
    key = f"{user['id']}:{horse['id']}"
    held = await db[COLLECTION].find_one({"open_key": key}, {"_id": 0})
    if held:
        if applies(held, await _grant(db, held.get("grant_id")), current, horse):
            raise HTTPException(409, ALREADY_OPEN)
        # It no longer asks for anything (the access ended, or already lasts that long): it closes as lapsed.
        await db[COLLECTION].update_one({"id": held["id"], "status": OPEN, "open_key": key},
                                        {"$set": {"status": LAPSED, "open_key": None, "decided_at": _stamp(current),
                                                  "updated_at": _stamp(current)}, "$inc": {"version": 1}})
    stamp = _stamp(current)
    row = {"id": f"pareq_{uuid.uuid4().hex[:16]}", "grant_id": grant["id"], "horse_id": horse["id"],
           "barn_id": horse.get("barn_id"), "provider_user_id": user["id"], "ends_at": hlg.iso(new_end),
           "current_ends_at": grant.get("ends_at"), "note": words, "status": OPEN, "open_key": key,
           "created_at": stamp, "updated_at": stamp, "decided_at": None, "decided_by_user_id": None,
           "explanation": None, "extended_to": None, "version": 1}
    await ensure_indexes(db)
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        raise HTTPException(409, ALREADY_OPEN) from None
    return provider_view(row, grant, current)


async def mine(db, user: Dict[str, Any], now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Per active provider access with an end date: the latest request on it, and whether the provider may ask now."""
    from core.provider_visits import completed_visit_since
    current = now or hlg.now_utc()
    items = []
    for grant in await hlg.active_grants_for_user(db, user, current):
        if not hlg.may_extend(grant, current):   # provider access, active, with an end date to move
            continue
        horse = await db.horses.find_one({"id": grant.get("horse_id")},
                                         {"_id": 0, "id": 1, "name": 1, "ownership_transfer_last_at": 1, hlg.LISTING_FIELD: 1})
        if not horse or not hlg.in_effect(grant, horse, current):
            continue
        latest = await db[COLLECTION].find({"grant_id": grant["id"], "provider_user_id": user.get("id")},
                                           {"_id": 0}).sort("created_at", -1).to_list(1)
        request = provider_view(latest[0], grant, current, horse) if latest else None
        held = await db[COLLECTION].find_one({"open_key": f"{user.get('id')}:{horse['id']}"}, {"_id": 0})
        waiting = bool(held and applies(held, await _grant(db, held.get("grant_id")), current, horse))
        holding = await _holding_decline(db, user, horse)
        after_visit = bool(holding and not await completed_visit_since(db, user.get("id"), horse["id"], holding))
        items.append({"grant_id": grant["id"], "horse_id": horse["id"], "horse_name": horse.get("name"),
                      "ends_at": grant.get("ends_at"), "request": request,
                      "can_ask": not waiting and not after_visit,
                      "ask_after_visit": after_visit})
    return items


async def withdraw(db, user: Dict[str, Any], request_id: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    current = now or hlg.now_utc()
    row = await db[COLLECTION].find_one({"id": request_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Request not found")
    done = await db[COLLECTION].update_one(
        {"id": request_id, "status": OPEN},
        {"$set": {"status": WITHDRAWN, "open_key": None, "decided_at": _stamp(current), "updated_at": _stamp(current)},
         "$inc": {"version": 1}})
    if not done.modified_count:
        raise HTTPException(409, "This request has already been answered or withdrawn.")
    fresh = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
    return provider_view(fresh, await _grant(db, fresh.get("grant_id")), current)


async def _deciding(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    """The horse, for someone who decides as its owner; 404 for anyone else, so a request's existence isn't shown."""
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse or not await hlg.decides_as_owner(db, user, horse):
        raise HTTPException(404, "Not found")
    return horse


async def for_horse(db, user: Dict[str, Any], horse_id: str, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """The open requests that still ask for something, for whoever decides as the horse's owner."""
    current = now or hlg.now_utc()
    horse = await _deciding(db, user, horse_id)
    items = []
    for row in await db[COLLECTION].find({"horse_id": horse_id, "status": OPEN}, {"_id": 0}).sort("created_at", 1).to_list(100):
        if applies(row, await _grant(db, row.get("grant_id")), current, horse):
            provider = await db.users.find_one({"id": row.get("provider_user_id")}, {"_id": 0, "full_name": 1, "role": 1})
            items.append(owner_view(row, provider))
    return items


async def decline(db, user: Dict[str, Any], request_id: str, explanation: Any = None,
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    current = now or hlg.now_utc()
    row = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Not found")
    horse = await _deciding(db, user, row.get("horse_id"))
    words = _text(explanation, "explanation", EXPLANATION_LIMIT)
    if not applies(row, await _grant(db, row.get("grant_id")), current, horse):
        raise HTTPException(409, "This request no longer asks for anything: it was answered or withdrawn, the access "
                                 "ended, or it already lasts that long.")
    stamp = _stamp(current)
    done = await db[COLLECTION].update_one(
        {"id": request_id, "status": OPEN},
        {"$set": {"status": DECLINED, "open_key": None, "decided_at": stamp, "decided_by_user_id": user.get("id"),
                  "explanation": words, "updated_at": stamp}, "$inc": {"version": 1}})
    if not done.modified_count:
        raise HTTPException(409, "This request has already been answered or withdrawn.")
    return {**(await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})), "_horse": horse}


async def answer_with_extension(db, grant_row: Dict[str, Any], new_end: datetime, actor: Dict[str, Any],
                                now: datetime) -> int:
    """Called by ``horse_ledger_grants.extend`` once an extension is saved: every open request on that access is
    answered by it, with the date given (which may differ from the one asked for). Never fails the extension."""
    try:
        stamp = _stamp(now)
        horse = await db.horses.find_one({"id": grant_row.get("horse_id")}, {"_id": 0, "ownership_transfer_last_at": 1})
        # Only requests made of the horse's owners now: one made before a sale lapsed with it, and stays lapsed.
        rows = await db[COLLECTION].find({"grant_id": grant_row.get("id"), "status": OPEN},
                                         {"_id": 0, "id": 1, "created_at": 1}).to_list(50)
        ids = [r["id"] for r in rows if not owners_changed(r, horse)]
        if not ids:
            return 0
        done = await db[COLLECTION].update_many(
            {"id": {"$in": ids}, "status": OPEN},
            {"$set": {"status": EXTENDED, "open_key": None, "extended_to": hlg.iso(new_end), "decided_at": stamp,
                      "decided_by_user_id": actor.get("id"), "updated_at": stamp}, "$inc": {"version": 1}})
        return int(getattr(done, "modified_count", 0) or 0)
    except Exception:  # noqa: BLE001 - the extension stands; an open request whose date is met reads lapsed
        logging.getLogger(__name__).exception("Access requests on %s were not answered", grant_row.get("id"))
        return 0


# ---- notices (in_app_notices only; a lost notice is logged, never a failed request) --------------------------------

def _day(value: Any) -> str:
    when = hlg.parse_iso(value)
    return when.strftime("%d %b %Y").lstrip("0") if when else "a later date"


async def tell_asked(db, row: Dict[str, Any], user: Dict[str, Any]) -> None:
    """Whoever decides as the owner (guardians routed as HLC routes them). Never barn management: it isn't theirs."""
    from core import provider_recommendations as pr
    try:
        horse = await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0})
        if not horse:
            return
        # Never who: the owner side includes readers who see access without who holds it (a paying-account link, a
        # minor owner; FF-07-R001, C27). Whoever decides sees the provider's name in the access panel.
        await pr._tell_owner_side(
            db, horse, key=f"pareq_new:{row['id']}", event="provider.access_request.created",
            title=f"A provider asked for more time with {horse.get('name') or 'a horse'}'s records",
            summary=(f"They asked for their access to last until {_day(row.get('ends_at'))} UTC. Nothing changes until "
                     "you extend it."),
            minor_summary="Your guardian decides it.", exclude=[row.get("provider_user_id")], now=_stamp(hlg.now_utc()))
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Access request notice failed for %s", row.get("id"))


async def tell_declined(db, row: Dict[str, Any]) -> None:
    """The provider: the owner side's explanation, never who declined, and when they may ask again."""
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    try:
        horse = row.get("_horse") or await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0}) or {}
        why = row.get("explanation")
        summary = (f"They said: {why}" if why else "No explanation was given.") + (
            " You can ask again after your next completed visit with this horse.")
        notice_id = f"pareq_declined_{row['id']}"
        stamp = _stamp(hlg.now_utc())
        await in_app_notices.update_one(db, {"id": notice_id}, {"$setOnInsert": {
            "id": notice_id, "user_id": row.get("provider_user_id"), "barn_id": row.get("barn_id"),
            "event_id": notice_id, "event_type": "provider.access_request.declined", "category": "providers",
            "title": f"The owner side declined more time with {horse.get('name') or 'a horse'}'s records"[:200],
            "summary": summary[:300], "link": PROVIDER_LINK, "link_label": "Open", "task_id": None,
            "subject_horse_ids": [row.get("horse_id")], "occurred_at": stamp, "read_at": None, "created_at": stamp}},
            upsert=True)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Access request decline notice failed for %s", row.get("id"))
