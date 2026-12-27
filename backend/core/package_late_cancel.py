"""FF-14-R007-b part 1 (EX5, TR-8): a family's late cancel uses a package credit, and the trainer can return it.

A late cancel uses what the completed lesson would have used. An agreement's unit comes first (FF-14-R002, GP5b). With
no unit, the rider's package credit is used: the same purchase completion would pick (``purchase_for``), under the same
checks. The cancel itself is never refused for the credit. While the purchase or lesson needs review, the late cancel
uses no credit, then or later: the lesson keeps no allocation state, only the reason ``late_cancel_review`` for the
trainer's sentence, and nothing moves. (A ``held`` state would read as a use still to be resolved: an invoice draft
flags it as unresolved and an undo refuses it.)

The credit is a ``lesson_credit_events`` entry like a completion's, with ``kind: "late_cancel"``. Its ``completed_at`` is
the moment the credit was used, which is the cancel's time: every reader of the events requires one
(``lesson_coverage_safety.package_hold``). A lesson whose late cancel used a credit can't be completed
(a cancelled lesson never is), so one lesson uses one credit at most.

The trainer returns the credit with the same action that returns a unit (``/lessons/{id}/allowance-return``). The
return follows the purchase's at-expiry terms once expiry was applied, exactly as undoing a completion does.

Only individual lessons, inside the trainer's coverage transaction, with ``allowance_counting`` and ``packages`` both on.
A group lesson's late cancel uses only its group allowance (GP6b), as completion holds a group lesson with a package.
A no-show uses nothing here: the trainer decides each time (C53).
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from fastapi import HTTPException

from core.tenancy import barn_filter

KIND = "late_cancel"
USED, RETURNED = "late_cancel", "returned"
REVIEW_REASON = "late_cancel_review"
NO_CREDIT_FIELDS = {"package_allocation_state": None, "package_allocation_reason": REVIEW_REASON}


def on() -> bool:
    from core import lesson_allowance as allowance, training_features as tf
    return allowance.on() and tf.enabled(tf.PACKAGES)


def counts(lesson: Dict[str, Any]) -> bool:
    """Whether this lesson's late cancel would use what the lesson would have used (the family is told before)."""
    from core import lesson_allowance as allowance
    return on() and allowance.counts(lesson)


async def use_credit(db, user, lesson: Dict[str, Any], decision, at: str, session) -> Dict[str, Any]:
    """The lesson fields for a late cancel that no unit covers: a credit used, none (the package needs review), or
    nothing (no package)."""
    from core import lesson_allowance as allowance, lesson_coverage_safety as coverage
    if not counts(lesson) or not allowance.package_used(decision):
        return {}
    purchase = await coverage.purchase_for(db, user, lesson, session)
    if not purchase:
        return {}
    if (decision.state == "review" or not coverage.protocol_ready() or coverage.package_hold(purchase)
            or await coverage.needs_review(db, user, lesson, session, decision=decision)):
        return dict(NO_CREDIT_FIELDS)
    event_id = f"{lesson['id']}:{KIND}:{uuid.uuid4().hex}"
    remaining = int(purchase.get("lesson_credits_remaining") or 0) - 1
    events = list(purchase.get("lesson_credit_events") or [])
    events.append({"id": event_id, "lesson_id": lesson["id"], "kind": KIND, "cancelled_at": at, "completed_at": at,
                   "restored": False})
    updates: Dict[str, Any] = {"lesson_credits_remaining": remaining, "updated_at": at, "lesson_credit_events": events}
    if remaining <= 0:
        updates.update(status="depleted", depleted_at=at)
    changed = await db.trainer_package_purchases.update_one(barn_filter(user, {
        "id": purchase["id"], "lesson_credits_remaining": purchase["lesson_credits_remaining"], "status": purchase["status"],
        "financial_effect": None,
        "lesson_credit_events": purchase["lesson_credit_events"] if "lesson_credit_events" in purchase else {"$exists": False}}),
        {"$set": updates}, session=session)
    if changed.matched_count != 1:
        return dict(NO_CREDIT_FIELDS)
    return {"package_credit_purchase_id": purchase["id"], "package_credit_event_id": event_id,
            "package_allocation_state": USED, "lesson_credits_remaining": remaining}


def returnable(lesson: Dict[str, Any]) -> bool:
    cancelled = bool(lesson.get("cancelled") or lesson.get("status") == "cancelled")
    return (cancelled and lesson.get("cancel_late") is True and lesson.get("package_allocation_state") == USED
            and bool(lesson.get("package_credit_purchase_id")) and bool(lesson.get("package_credit_event_id")))


def ever_used(lesson: Optional[Dict[str, Any]]) -> bool:
    """A credit a late cancel used, or returned, which the trainer may act on after the switches are off."""
    return (lesson or {}).get("package_allocation_state") in (USED, RETURNED) and bool((lesson or {}).get("package_credit_event_id"))


def recorded(lesson: Dict[str, Any], request_id: str, user_id: str, note: Optional[str]) -> bool:
    """Whether this request is the credit return already recorded on the lesson (same id, actor and note)."""
    prior = lesson.get("package_return")
    if lesson.get("package_allocation_state") != RETURNED or not isinstance(prior, dict) or prior.get("request_id") != request_id:
        return False
    if prior.get("by_user_id") != user_id or prior.get("note") != note:
        raise HTTPException(409, {"code": "request_id_reused", "effect": "not_recorded",
                                  "message": "This request id was already used for a different return."})
    return True


REVIEW = {"code": "lesson_package_review_required", "effect": "not_recorded",
          "message": "Credit not returned. This lesson's package needs review first."}


async def return_credit(db, user, lesson: Dict[str, Any], *, trainer_id: str, request_id: str, note: Optional[str], at: str,
                        session) -> Dict[str, Any]:
    """Return the credit this lesson's late cancel used, in the caller's coverage transaction. Gives the lesson fields;
    refuses with ``lesson_package_review_required`` when the purchase can't take the credit back as it stands."""
    from core import lesson_coverage_safety as coverage, trainer_package_expiry as package_expiry
    purchase_id, event_id = lesson["package_credit_purchase_id"], lesson["package_credit_event_id"]
    purchase = await db.trainer_package_purchases.find_one(barn_filter(user, {
        "id": purchase_id, "rider_id": lesson.get("rider_id"), "trainer_user_id": trainer_id}), {"_id": 0}, session=session)
    if not purchase or coverage.package_hold(purchase):
        raise HTTPException(409, REVIEW)
    events = list(purchase.get("lesson_credit_events") or [])
    matching = [item for item in events if item.get("id") == event_id and item.get("lesson_id") == lesson["id"]
                and item.get("kind") == KIND and item.get("restored") is False]
    if len(matching) != 1:
        raise HTTPException(409, REVIEW)
    returned = package_expiry.returned_credit(purchase, lesson_id=lesson["id"], at=at, reason="late_cancel_returned")
    restored = int(purchase.get("lesson_credits_remaining") or 0) + (0 if returned else 1)
    expired_after = package_expiry.expired_out(purchase) + (1 if returned else 0)
    if restored + int(purchase.get("refunded_credits") or 0) + expired_after > int(purchase.get("lesson_credits_total") or 0):
        raise HTTPException(409, REVIEW)
    revised = [{**item, "restored": True, "restored_at": at, "restored_reason": "trainer_returned"}
               if item.get("id") == event_id else item for item in events]
    # Finance's operators are applied verbatim; their "$set" keys join this one (as undoing a completion does).
    extra = dict(returned or {})
    extra_set = extra.pop("$set", {})
    own_set = {"lesson_credits_remaining": restored, "lesson_credit_events": revised, "updated_at": at,
               **({} if returned else {"status": "active", "depleted_at": None})}
    if set(own_set) & set(extra_set):
        raise RuntimeError(f"Late-cancel return and package expiry both set {sorted(set(own_set) & set(extra_set))}")
    changed = await db.trainer_package_purchases.update_one(barn_filter(user, {
        "id": purchase_id, "lesson_credits_remaining": purchase["lesson_credits_remaining"], "financial_effect": None,
        "lesson_credit_events": events}), {"$set": {**own_set, **extra_set}, **extra}, session=session)
    if changed.matched_count != 1:
        raise HTTPException(409, REVIEW)
    return {"package_allocation_state": RETURNED, "lesson_credits_remaining": restored,
            "package_return": {"request_id": request_id, "by_user_id": user["id"], "note": note, "at": at}}
