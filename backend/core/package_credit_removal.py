"""FF-14-R007 (b), part 2: a trainer removes lesson credits from a purchase, with a reason.

A trainer may remove credits that no lesson used: a monthly lesson that was missed or cancelled, for example. This
is not the default way a credit goes. Only the purchase's own trainer may do it, one removal at a time, and always
with a reason, which the buyer reads in the purchase's Credit History (core/package_credit_history).

Removed credits are gone for good. The refund path pays only from ``lesson_credits_remaining``, so a credit removed
here is not refundable afterwards.

A removal is refused:
- on a purchase that is not active (a pending or failed payment, or one already depleted or refunded);
- while a financial effect is claimed (a refund in flight) or the purchase's projection holds it;
- while its credits have expired and the expiry hasn't been applied yet (the hourly sweep does that), or its expiry
  can't be read: the purchase's terms, not the trainer, say what happens to expired credits;
- below zero, and below the credits that lessons already booked, or asked for and not yet answered, will use
  (``booked_floor``), counted when the request is handled, just before the write. The compare-and-set guards the
  balance, not bookings: a lesson booked between that count and the write isn't counted;
- when the balance the trainer saw has changed since (``remaining_seen``).

Each removal appends one entry to ``credit_corrections`` with the balance before and after. The list is append-only.
``lesson_credits_remaining`` is lowered with a compare-and-set, ``removed_credits`` counts the credits removed, and
the purchase is depleted at 0. The same request id answers the first result. Behind TRAINING_FEATURES ``packages``.

The buyer is told in the app, once: the same write records a notice owed (kind ``credits_removed``) on the purchase,
in the list the account-credit notices use (core/trainer_credit_ledger, NOTICES_OWED). It is written right after,
keyed on the correction, and pulled once written; if that fails the package expiry sweep resends it. The answer says
whether the notice is in the buyer's notices yet (``notice``: ``written`` or ``owed``), never that it was "sent".
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

KIND = "removed"
REASON_MAX = 500


def notice_readable(owed: Dict[str, Any]) -> bool:
    """Whether an owed removal notice has what its words need (trainer_credit_ledger._readable)."""
    return (all(isinstance(owed.get(k), str) and owed[k].strip()
                for k in ("correction_id", "purchase_id", "payer_user_id", "reason"))
            and type(owed.get("credits")) is int and owed["credits"] > 0)


def notice_doc(owed: Dict[str, Any], at: str) -> Dict[str, Any]:
    """The buyer's in-app notice for one removal (trainer_credit_ledger._notice_doc). Only the purchase's own trainer
    can remove credits (``remove``), so the words can say who did."""
    n = owed["credits"]
    return {
        "id": f"trainer-package-credits-removed-{owed['correction_id']}",
        "user_id": owed["payer_user_id"],
        "event_id": owed["correction_id"],
        "event_type": "trainer_package.credits_removed",
        "category": "trainer_packages",
        "title": "Lesson Credits Removed",
        "summary": f"{n} lesson credit{'s' if n != 1 else ''} removed by your trainer. Reason: {owed['reason']}",
        "link": f"/billing/trainer-packages/{owed['purchase_id']}",
        "link_label": "View purchase",
        "task_id": None,
        "subject_horse_ids": [],
        "occurred_at": owed.get("at") or at,
        "read_at": None,
        "created_at": at,
    }


def _owed(row: Dict[str, Any], correction_id: str) -> Optional[Dict[str, Any]]:
    from core import trainer_credit_ledger as ledger
    held = row.get(ledger.NOTICES_OWED)
    return next((o for o in held if isinstance(o, dict) and o.get("kind") == ledger.CREDITS_REMOVED
                 and o.get("correction_id") == correction_id), None) if isinstance(held, list) else None


async def _tell_buyer(db, row: Dict[str, Any], correction_id: str, at: str) -> str:
    """Write the buyer's notice if it is still owed: ``written`` once it is in their notices, else ``owed``."""
    from core import trainer_credit_ledger as ledger
    owed = _owed(row, correction_id)
    if owed is None:
        return "written"  # only a written notice is ever pulled
    return "written" if await ledger.send_notice(db, {**owed, "purchase_id": row["id"]}, at=at) else "owed"


def on() -> bool:
    from core import training_features as tf
    return tf.enabled(tf.PACKAGES)


def _refuse(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "effect": "not_recorded", "message": message})


def _corrections(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    found = row.get("credit_corrections")
    return [e for e in found if isinstance(e, dict)] if isinstance(found, list) else []


def removals(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The removals as a purchase list shows them, oldest first: no actor id and no request id."""
    shown = [{"credits": e["credits"], "reason": e["reason"], "at": e["at"],
              "remaining_before": e["remaining_before"], "remaining_after": e["remaining_after"]}
             for e in _corrections(row)
             if e.get("kind") == KIND and type(e.get("credits")) is int and e["credits"] > 0
             and isinstance(e.get("reason"), str) and e["reason"].strip() and isinstance(e.get("at"), str) and e["at"]
             and type(e.get("remaining_before")) is int and type(e.get("remaining_after")) is int]
    return sorted(shown, key=lambda e: e["at"])


def recorded(row: Dict[str, Any], request_id: str, *, user_id: str, credits: int, reason: str) -> Optional[Dict[str, Any]]:
    """The removal this request already made, or None. The same id with another actor, count or reason is refused."""
    for entry in _corrections(row):
        if entry.get("request_id") != request_id:
            continue
        if (entry.get("kind"), entry.get("by_user_id"), entry.get("credits"), entry.get("reason")) != (KIND, user_id, credits, reason):
            raise _refuse(409, "request_id_reused", "This request was already used for a different change.")
        return entry
    return None


async def booked_floor(db, purchase: Dict[str, Any], *, now: Optional[datetime] = None) -> int:
    """How many credits of this purchase the rider's booked lessons will use.

    No lesson holds a credit before it is completed: completion chooses the purchase then (``purchase_for``). So the
    rider's lessons with this trainer that are not completed, cancelled or deleted, and the rider's lesson requests to
    this trainer still waiting for an answer (each books a lesson if approved; a request to move a lesson books none),
    are taken in start order, and each
    takes a credit the way completion would: the soonest-expiring usable purchase with credits left. The count is
    the lessons that land on this purchase. Any lesson may take one, a group lesson included (with allowance counting
    off, completion takes a package credit for it too), and an agreement's units are not counted against it: the count
    keeps more credits for the buyer, never fewer."""
    from core import package_terms
    trainer, rider, barn = purchase.get("trainer_user_id"), purchase.get("rider_id"), purchase.get("barn_id")
    if not (trainer and rider):
        return 0
    lessons = await db.lessons.find(
        {"barn_id": barn, "rider_id": rider, "$or": [{"trainer_id": trainer}, {"trainer_user_id": trainer}],
         "completed": {"$ne": True}, "cancelled": {"$ne": True}, "status": {"$nin": ["completed", "cancelled"]},
         "deleted_at": {"$exists": False}},
        {"_id": 0, "id": 1, "start_time": 1}).to_list(length=None)
    from core import lesson_booking_requests as booking
    lessons += await db[booking.REQUESTS].find(
        {"barn_id": barn, "rider_id": rider, "trainer_user_id": trainer, "status": booking.PENDING,
         "kind": {"$in": ["opening", "extra"]}}, {"_id": 0, "id": 1, "start_time": 1}).to_list(length=None)
    purchases = await db.trainer_package_purchases.find(
        {"barn_id": barn, "rider_id": rider, "trainer_user_id": trainer, "status": "active",
         "lesson_credits_remaining": {"$gt": 0}}, {"_id": 0}).to_list(length=None)
    left = {p["id"]: int(p.get("lesson_credits_remaining") or 0) for p in purchases}
    count = 0
    for lesson in sorted(lessons, key=lambda row: str(row.get("start_time") or "")):
        usable = [p for p in purchases if left[p["id"]] > 0 and package_terms.usable_for(p, lesson.get("start_time"), now)]
        if not usable:
            continue
        chosen = min(usable, key=package_terms.selection_key)
        left[chosen["id"]] -= 1
        count += chosen["id"] == purchase.get("id")
    return count


def _answer(row: Dict[str, Any], entry: Dict[str, Any], *, fresh: bool, notice: str) -> Dict[str, Any]:
    return {"purchase_id": row.get("id"), "lesson_credits_remaining": row.get("lesson_credits_remaining"),
            "status": row.get("status"), "correction_id": entry.get("id"), "credits_removed": entry.get("credits"),
            "remaining_before": entry.get("remaining_before"), "remaining_after": entry.get("remaining_after"),
            "notice": notice, "fresh": fresh}


async def remove(db, user: Dict[str, Any], purchase_id: str, *, request_id: str, credits: int, reason: str,
                 remaining_seen: int, now: Optional[datetime] = None) -> Dict[str, Any]:
    from core.billing_projection import project_package_purchase
    if not on():
        raise HTTPException(404, "Not found")
    reason = reason.strip()
    if not reason:
        raise _refuse(422, "reason_required", "Give the reason the buyer will read.")
    if len(reason) > REASON_MAX:
        raise _refuse(422, "reason_too_long", f"Keep the reason to {REASON_MAX} characters.")
    row = await db.trainer_package_purchases.find_one({"id": purchase_id, "trainer_user_id": user["id"]}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Package purchase not found")
    at = (now or datetime.now(timezone.utc)).isoformat()
    done = recorded(row, request_id, user_id=user["id"], credits=credits, reason=reason)
    if done:
        return _answer(row, done, fresh=False, notice=await _tell_buyer(db, row, done["id"], at))
    if row.get("status") != "active":
        raise _refuse(409, "package_not_active", "Credits can be removed only from an active purchase.")
    remaining = row.get("lesson_credits_remaining")
    payer = row.get("purchased_by_user_id")
    if (row.get("financial_effect") is not None or project_package_purchase(row)["hold"] or type(remaining) is not int
            or not (isinstance(payer, str) and payer)):  # a buyer who can't be told is never removed from
        raise _refuse(409, "lesson_package_review_required", "No credits removed. This purchase needs review first.")
    from core import package_terms
    if not package_terms.usable_for(row, None, now):  # the same test a lesson's completion uses, at this moment
        if package_terms._instant(row.get("credit_expires_at")) is None:  # terms that expire, with no readable date
            raise _refuse(409, "lesson_package_review_required", "No credits removed. This purchase needs review first.")
        raise _refuse(409, "package_credits_expired",
                      "These credits have expired, so none can be removed. The purchase's terms say what happens to them.")
    if remaining != remaining_seen:
        raise _refuse(409, "package_balance_changed", "The credits left on this purchase changed. Read it again.")
    if credits > remaining:
        raise _refuse(409, "package_credits_short", f"Only {remaining} credit{'' if remaining == 1 else 's'} left.")
    floor = await booked_floor(db, row, now=now)
    if remaining - credits < floor:
        most = max(0, remaining - floor)
        raise _refuse(409, "package_credits_booked",
                      f"Booked or requested lessons will use {floor} credit{'' if floor == 1 else 's'} from this purchase. "
                      + (f"You can remove up to {most}." if most else "None can be removed now."))
    from core import trainer_credit_ledger as ledger
    after = remaining - credits
    entry = {"id": str(uuid.uuid4()), "kind": KIND, "credits": credits, "reason": reason, "by_user_id": user["id"],
             "at": at, "request_id": request_id, "remaining_before": remaining, "remaining_after": after}
    owed = {"kind": ledger.CREDITS_REMOVED, "correction_id": entry["id"], "purchase_id": purchase_id,
            "payer_user_id": payer, "credits": credits, "reason": reason, "at": at}
    sets: Dict[str, Any] = {"lesson_credits_remaining": after, "updated_at": at}
    if after == 0:
        sets.update(status="depleted", depleted_at=at)
    result = await db.trainer_package_purchases.update_one(
        {"id": purchase_id, "trainer_user_id": user["id"], "status": "active", "lesson_credits_remaining": remaining,
         "financial_effect": None, "credit_corrections.request_id": {"$ne": request_id}},
        {"$set": sets, "$inc": {"removed_credits": credits},
         "$push": {"credit_corrections": entry, ledger.NOTICES_OWED: owed}})
    if result.modified_count != 1:
        fresh = await db.trainer_package_purchases.find_one({"id": purchase_id, "trainer_user_id": user["id"]}, {"_id": 0}) or {}
        done = recorded(fresh, request_id, user_id=user["id"], credits=credits, reason=reason)
        if done:
            return _answer(fresh, done, fresh=False, notice=await _tell_buyer(db, fresh, done["id"], at))
        raise _refuse(409, "package_balance_changed", "The credits left on this purchase changed. Read it again.")
    told = await ledger.send_notice(db, owed, at=at)
    return _answer({**row, **sets}, entry, fresh=True, notice="written" if told else "owed")
