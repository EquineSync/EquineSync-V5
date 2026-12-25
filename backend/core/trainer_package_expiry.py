"""What happens to a trainer package's lesson credits when they expire (FF-14-R006).

Training (core/package_terms.py, PR #769) snapshots each purchase's expiry terms
and stops expired credits covering lessons. This module is Finance's half: it
takes the expired credits out of the balance, so they can never cover a lesson
or become refundable afterwards, and records what the trainer's terms say happens
to them. Founder, 31 Oct 2026 05:29Z:

- ``forfeit`` (the default): the credits move into ``forfeited_credits``.
- ``refund``: the credits move into ``refund_due_credits`` and the trainer is
  told. Nothing is paid here. The trainer confirms the refund later, as cash
  through the existing trainer-package refund path or as account credit, which
  the trainer chooses what it can be spent on and which carries no fee.

``apply_expiry`` is the one call Training's at-expiry sweep makes. It reads the
purchase's own snapshot (never terms from a caller) and is idempotent on
(purchase, terms version, expiry instant): every terminal outcome writes
``expiry_applied_key``, so a repeat or a concurrent call returns the first
outcome and moves nothing twice. No Stripe call is made anywhere in this module.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core import package_terms

logger = logging.getLogger("equinesync.trainer_package_expiry")
REVIEWS = "trainer_package_expiry_reviews"
APPLICABLE_STATUSES = ("active", "depleted")

FORFEITED = "forfeited"
REFUND_DUE = "refund_due"
ALREADY_APPLIED = "already_applied"
NOT_DUE = "not_due"
NOTHING_LEFT = "nothing_left"
UNREADABLE = "unreadable"
CONFLICT = "conflict"


def expiry_key(purchase: Dict[str, Any]) -> str:
    """The idempotency key: a deliberate change to the terms or the expiry instant is a new key."""
    terms = purchase.get("credit_expiry") if isinstance(purchase.get("credit_expiry"), dict) else {}
    return f"{terms.get('terms_version')}:{purchase.get('credit_expires_at')}"


def _result(outcome: str, purchase_id: str, credits: int = 0, entry_id: Optional[str] = None,
            notice_pending: bool = False) -> Dict[str, Any]:
    """``notice_pending`` is true when the trainer's refund-due notice is still owed after this
    call (its write failed, or its refund-due entry cannot be found and needs a person), so the
    caller can count it as a failure and call again."""
    return {"outcome": outcome, "purchase_id": purchase_id, "credits": int(credits), "entry_id": entry_id,
            "notice_pending": bool(notice_pending)}


def _unreadable_reason(purchase: Dict[str, Any]) -> Optional[str]:
    """Why the purchase's expiry cannot be acted on, or None when it can."""
    if purchase.get("credit_expiry_unreadable"):
        return "terms_unreadable_at_activation"
    terms = purchase.get("credit_expiry")
    if terms.get("at_expiry") not in package_terms.AT_EXPIRY:
        return "at_expiry_unknown"
    if terms.get("at_expiry") == "refund" and terms.get("refund_form") not in package_terms.REFUND_FORMS:
        return "refund_form_unknown"
    if package_terms._instant(purchase.get("credit_expires_at")) is None:
        return "expiry_instant_unreadable"
    if not isinstance(purchase.get("lesson_credits_remaining"), int) or purchase["lesson_credits_remaining"] < 0:
        return "balance_unreadable"
    return None


def _scope(purchase: Dict[str, Any], key: str) -> Dict[str, Any]:
    """The exact purchase that was read: same balance, no held refund, expiry not yet applied."""
    return {"id": purchase["id"], "lesson_credits_remaining": purchase.get("lesson_credits_remaining"),
            "expiry_applied_key": {"$ne": key},
            "$or": [{"financial_effect": None}, {"financial_effect": {"$exists": False}}]}


def _depleted(purchase: Dict[str, Any], at: str) -> Dict[str, Any]:
    """No usable credit is left, as when the last lesson spends one."""
    return {} if purchase.get("status") == "depleted" else {"status": "depleted", "depleted_at": at}


def _stamp(key: str, outcome: str, at: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"expiry_applied_key": key, "expiry_outcome": outcome, "expiry_applied_at": at, "updated_at": at, **(extra or {})}


def _notice_entry(purchase: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The refund-due entry whose trainer notice is still owed (rows from before
    expiry_notice_entry_id fall back to the applied entry)."""
    eid = purchase.get("expiry_notice_entry_id") or purchase.get("expiry_applied_entry_id")
    return next((e for e in purchase.get("refund_due") or [] if e.get("id") == eid), None)


async def apply_expiry(db, purchase_id: str, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Apply the purchase's own at-expiry terms once. See the module docstring for the outcomes.

    A refund-due notice still owed is settled first, whatever the key, status or terms say
    now: a later terms change (which unsets expiry_applied_key) never strands it. Buyer
    notices owed for account credit issued from the purchase are resent first too; one that
    still fails sets ``notice_pending`` on the result but does not stop the rest."""
    now = now or datetime.now(timezone.utc)
    at = now.isoformat()
    purchase = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0})
    if not purchase:
        return _result(NOT_DUE, purchase_id)
    credit_notices_owed = False
    from core import trainer_credit_ledger as credit
    if purchase.get(credit.NOTICES_OWED):
        # Buyer notices for account credit already issued (FU-FIN-01). Each is keyed on its own
        # ledger entry, so an owed one never blocks the rest of this call; it is reported.
        credit_notices_owed = not await credit.resend_owed(db, purchase, at=at)
        purchase = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0}) or purchase
    if purchase.get("expiry_notice_pending"):
        entry = _notice_entry(purchase)
        if not (entry and await _notify_refund_due(db, purchase, entry, at=at)):
            # The owed notice stays the purchase's one open obligation: nothing new is applied
            # (which could overwrite its reference) until it is written. The caller retries.
            return _result(CONFLICT, purchase_id, notice_pending=True)
        purchase = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0}) or purchase
    result = await _apply(db, purchase, now)
    if credit_notices_owed:
        result["notice_pending"] = True
    return result


async def _apply(db, purchase: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    at, purchase_id = now.isoformat(), purchase["id"]
    terms = purchase.get("credit_expiry")
    if not (isinstance(terms, dict) and terms.get("expires")) and not purchase.get("credit_expiry_unreadable"):
        return _result(NOT_DUE, purchase_id)
    key = expiry_key(purchase)
    if purchase.get("expiry_applied_key") == key:
        return _result(ALREADY_APPLIED, purchase_id, purchase.get("expiry_applied_credits") or 0,
                       purchase.get("expiry_applied_entry_id"))
    if not package_terms.in_force(purchase):
        # Credit expiry is off (TRAINING_FEATURES, 16 Nov 2026): nothing new expires, whoever
        # calls. An owed notice was settled above, before this.
        return _result(NOT_DUE, purchase_id)
    if purchase.get("status") not in APPLICABLE_STATUSES:
        return _result(NOT_DUE, purchase_id)

    reason = _unreadable_reason(purchase) if isinstance(terms, dict) or purchase.get("credit_expiry_unreadable") else None
    if reason:
        # Recorded once and set aside for a person; nothing moves. Whoever repairs the
        # terms clears expiry_applied_key so the next sweep reconsiders the purchase.
        changed = await db.trainer_package_purchases.update_one(
            {"id": purchase_id, "expiry_applied_key": {"$ne": key}},
            {"$set": _stamp(key, UNREADABLE, at, {"expiry_unreadable_reason": reason})})
        if changed.matched_count == 1:
            await db[REVIEWS].update_one(
                {"_id": f"{purchase_id}:{key}"},
                {"$setOnInsert": {"purchase_id": purchase_id, "trainer_user_id": purchase.get("trainer_user_id"),
                                  "key": key, "reason": reason, "recorded_at": at}},
                upsert=True)
            logger.warning("trainer package %s expiry needs review: %s", purchase_id, reason)
        return _result(UNREADABLE, purchase_id)

    ends = package_terms._instant(purchase.get("credit_expires_at"))
    if now < ends:
        return _result(NOT_DUE, purchase_id)
    remaining = purchase["lesson_credits_remaining"]
    if remaining == 0:
        changed = await db.trainer_package_purchases.update_one(
            _scope(purchase, key), {"$set": _stamp(key, NOTHING_LEFT, at, {"expiry_applied_credits": 0})})
        return _result(NOTHING_LEFT if changed.matched_count == 1 else CONFLICT, purchase_id)
    if terms["at_expiry"] == "forfeit":
        return await forfeit(db, purchase, key=key, now=now)
    return await record_refund_due(db, purchase, key=key, refund_form=terms["refund_form"], now=now)


async def forfeit(db, purchase: Dict[str, Any], *, key: str, now: datetime) -> Dict[str, Any]:
    """Move every remaining credit into forfeited_credits, with an append-only record."""
    at, credits = now.isoformat(), int(purchase["lesson_credits_remaining"])
    entry = {"id": str(uuid.uuid4()), "at": at, "credits": credits, "actor": "expiry", "key": key,
             "terms_version": purchase["credit_expiry"].get("terms_version"),
             "credit_expires_at": purchase.get("credit_expires_at")}
    changed = await db.trainer_package_purchases.update_one(
        _scope(purchase, key),
        {"$set": {"lesson_credits_remaining": 0, **_depleted(purchase, at),
                  **_stamp(key, FORFEITED, at, {"expiry_applied_credits": credits, "expiry_applied_entry_id": entry["id"]})},
         "$inc": {"forfeited_credits": credits},
         "$push": {"credit_forfeits": entry}})
    if changed.matched_count != 1:
        return _result(CONFLICT, purchase["id"])
    return _result(FORFEITED, purchase["id"], credits, entry["id"])


async def record_refund_due(db, purchase: Dict[str, Any], *, key: str, refund_form: str, now: datetime) -> Dict[str, Any]:
    """Hold every remaining credit as refund due and tell the trainer; nothing is paid here."""
    at, credits = now.isoformat(), int(purchase["lesson_credits_remaining"])
    entry = {"id": str(uuid.uuid4()), "at": at, "credits": credits, "refund_form": refund_form, "state": "due",
             "key": key, "terms_version": purchase["credit_expiry"].get("terms_version"),
             "credit_expires_at": purchase.get("credit_expires_at")}
    changed = await db.trainer_package_purchases.update_one(
        _scope(purchase, key),
        {"$set": {"lesson_credits_remaining": 0, **_depleted(purchase, at),
                  **_stamp(key, REFUND_DUE, at, {"expiry_applied_credits": credits, "expiry_applied_entry_id": entry["id"],
                                                 # Cleared only once the trainer's notice exists, so a lost
                                                 # notice is resent by the next apply_expiry call.
                                                 "expiry_notice_pending": bool(purchase.get("trainer_user_id")),
                                                 "expiry_notice_entry_id": entry["id"]})},
         "$inc": {"refund_due_credits": credits},
         "$push": {"refund_due": entry}})
    if changed.matched_count != 1:
        return _result(CONFLICT, purchase["id"])
    sent = await _notify_refund_due(db, purchase, entry, at=at)
    return _result(REFUND_DUE, purchase["id"], credits, entry["id"], notice_pending=not sent)


async def _notify_refund_due(db, purchase: Dict[str, Any], entry: Dict[str, Any], *, at: str) -> bool:
    """Tell the trainer, once: the notice has an id fixed by the refund-due entry, so a
    resend after a lost write never duplicates it. A failure leaves the purchase's
    expiry_notice_pending set for the next call; the recorded refund due stands."""
    if not purchase.get("trainer_user_id"):
        # Nobody to tell: nothing is owed, so a flag left from an earlier trainer is cleared.
        await db.trainer_package_purchases.update_one(
            {"id": purchase["id"], "expiry_notice_pending": True}, {"$set": {"expiry_notice_pending": False}})
        return True
    credits, form = int(entry["credits"]), ("account credit" if entry.get("refund_form") == "account_credit" else "a refund")
    notice = {
        "id": f"trainer-package-expiry-due-{entry['id']}",
        "user_id": purchase["trainer_user_id"],
        "event_id": entry["id"],
        "event_type": "trainer_package.expiry_refund_due",
        "category": "trainer_packages",
        "title": f"Expired credits to return: {purchase.get('package_name') or 'a package'}",
        "summary": (f"{credits} lesson credit{'s' if credits != 1 else ''} expired. Your terms return them as "
                    f"{form}; review and confirm it."),
        "link": f"/billing/trainer-packages/{purchase['id']}",
        "link_label": "Review",
        "task_id": None,
        "subject_horse_ids": [],
        "occurred_at": entry.get("at") or at,
        "read_at": None,
        "created_at": at,
    }
    try:
        # Keyed on _id (unique by definition), so two racing resends insert one notice;
        # readers drop _id and use `id`.
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.update_one(db, {"_id": notice["id"]}, {"$setOnInsert": notice}, upsert=True)
    except Exception:
        logger.exception("trainer package %s: refund-due notice not written; it is retried", purchase["id"])
        return False
    await db.trainer_package_purchases.update_one(
        {"id": purchase["id"], "expiry_notice_pending": True,
         "$or": [{"expiry_notice_entry_id": entry["id"]},
                 {"expiry_notice_entry_id": {"$exists": False}, "expiry_applied_entry_id": entry["id"]}]},
        {"$set": {"expiry_notice_pending": False, "expiry_notice_sent_at": at}})
    return True


def expired_out(purchase: Dict[str, Any]) -> int:
    """Credits taken out of the balance at expiry: neither used nor refunded."""
    return int(purchase.get("forfeited_credits") or 0) + int(purchase.get("refund_due_credits") or 0)


def returned_credit(purchase: Dict[str, Any], *, lesson_id: str, at: str,
                    reason: str = "lesson_reopened") -> Optional[Dict[str, Any]]:
    """Where a credit goes when a lesson that spent it is undone after expiry was
    applied: it is an expired credit, so it follows the purchase's own at-expiry
    terms instead of rejoining the balance. Returns the extra update operators, or
    None when expiry has not been applied (the credit rejoins the balance).

    A returned refund-due credit is a new obligation (Training, 1 Nov, FU-FIN-02): the trainer
    is told with the same refund-due notice, keyed on the new entry, unless one is still owed
    for an earlier entry (its single slot is never overwritten; the trainer confirms every held
    entry together anyway). A purchase already settled ("refunded") goes back to the held
    refund-due state, "depleted", never "active": the credit is expired and must not be spent.
    The caller applies these operators verbatim in its own transaction, merging "$set" keys. ``reason`` says why the
    credit came back: a lesson reopened, or a late cancel's credit returned (FF-14-R007 b)."""
    if (purchase.get("expiry_applied_key") != expiry_key(purchase)
            or purchase.get("expiry_outcome") not in (FORFEITED, REFUND_DUE, NOTHING_LEFT)):
        return None  # before this expiry was applied: the credit rejoins the balance, as always
    terms = purchase.get("credit_expiry") or {}
    entry = {"id": str(uuid.uuid4()), "at": at, "credits": 1, "lesson_id": lesson_id, "key": purchase.get("expiry_applied_key"),
             "terms_version": terms.get("terms_version"), "credit_expires_at": purchase.get("credit_expires_at")}
    if terms.get("at_expiry") == "refund":
        ops = {"$inc": {"refund_due_credits": 1},
               "$push": {"refund_due": {**entry, "refund_form": terms.get("refund_form"), "state": "due",
                                        "reason": reason}}}
        sets = {}
        # A notice still owed for an entry already settled (confirmed before the resend) is
        # moot: the new entry takes the slot. One owed for a held entry, or whose entry cannot
        # be found (it needs a person), is left as it is.
        pending = _notice_entry(purchase) if purchase.get("expiry_notice_pending") else None
        if not purchase.get("expiry_notice_pending") or (pending is not None and pending.get("state") != "due"):
            sets.update({"expiry_notice_pending": True, "expiry_notice_entry_id": entry["id"]})
        if purchase.get("status") == "refunded":
            sets.update({"status": "depleted", "refund_due_reopened_at": at})
        if sets:
            ops["$set"] = sets
        return ops
    return {"$inc": {"forfeited_credits": 1}, "$push": {"credit_forfeits": {**entry, "actor": reason}}}
