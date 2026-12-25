"""Account credit a client holds with a trainer (FF-14-R006).

Founder, 31 Oct 2026 05:29Z: a refund of expired lesson credits may be issued as
account credit; the trainer chooses what the credit may be spent on, and no
platform fee is charged when it is spent. This module is the ledger: one wallet
per (barn, trainer, payer) with an append-only entry log. The trainer keeps the
cash they were paid, so the credit is the trainer's obligation, not
EquineSync's; nothing here calls Stripe.

Writes run inside the caller's MongoDB transaction (``in_transaction``), so a
wallet balance and its entry always commit together. Each entry carries a
``source_ref`` with a unique index: issuing for the same source twice returns
the first entry and moves nothing again. Spending is a later slice.

Founder question C14 (open since 31 Oct) decides what a credit is worth and what
it may be spent on. Until it is answered both are refused: ``credit_value_cents``
and ``set_spend_scope`` raise ``Undecided``, so no credit can be issued and no
scope saved. Answering C14 changes ``CREDIT_VALUE_RULE`` and ``SPEND_SCOPES`` here
and nothing else.

Behind ``FINANCE_FEATURES=account_credit`` (off unless named).
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional, Tuple

from core import finance_features

logger = logging.getLogger("equinesync.trainer_credit_ledger")

FEATURE = finance_features.ACCOUNT_CREDIT
WALLETS = "trainer_credit_wallets"
ENTRIES = "trainer_credit_entries"
SETTINGS = "trainer_credit_settings"
_indexed: set = set()
# On a purchase: the buyer notices owed for credit issued from it (FU-FIN-01). Pushed inside the
# credit's transaction, pulled once written; Training's expiry sweep resends what is left
# (core/package_expiry_sweep.py -> trainer_package_expiry.apply_expiry). That sweep runs only
# while TRAINING_FEATURES names packages; an expiry itself, the only way credit is ever held for
# confirmation, also needs credit_expiry. A notice owed while packages is off waits for it to be on again.
# The list holds two kinds: a record with no ``kind`` is an account-credit notice, keyed on its ledger
# ``entry_id``; one with kind ``credits_removed`` is a lesson credit removal's notice (FF-14-R007 b,
# core/package_credit_removal), keyed on its ``correction_id``. Any other kind is never read as either.
NOTICES_OWED = "account_credit_notices_owed"
CREDITS_REMOVED = "credits_removed"

# ---- C14 seam: refused until the founder answers ----
# What a credit confirmed from a refund due is worth: "proceeds" (C14 a, the
# trainer's proceeds for the expired credits) or "cash_refund" (C14 b, what the cash
# refund would have been, fee included on a whole unused package). None = undecided.
CREDIT_VALUE_RULES = ("proceeds", "cash_refund")
CREDIT_VALUE_RULE: Optional[str] = None
# What a trainer may let the credit be spent on (founder: the trainer chooses). Empty =
# undecided. The candidates put to the founder; the first answered becomes the default.
CANDIDATE_SPEND_SCOPES = ("packages", "packages_and_invoices", "anything")
SPEND_SCOPES: Tuple[str, ...] = ()


class Undecided(Exception):
    """A rule the founder has not decided yet (C14): the action is refused."""


class DuplicateSource(Exception):
    """``issue(require_new=True)`` found an entry already issued for this source."""


def enabled(env=None) -> bool:
    return finance_features.enabled(FEATURE, env)


def wallet_id(barn_id: str, trainer_user_id: str, payer_user_id: str) -> str:
    return f"{barn_id}|{trainer_user_id}|{payer_user_id}"


def credit_value_cents(plan: Dict[str, Any]) -> int:
    """What a refund due confirmed as account credit is worth, from its refund plan.
    Raises ``Undecided`` until C14 sets ``CREDIT_VALUE_RULE``."""
    if CREDIT_VALUE_RULE == "proceeds":
        return int(plan["proceeds_refunded_cents"])
    if CREDIT_VALUE_RULE == "cash_refund":
        return int(plan["refund_cents"])
    raise Undecided("Account credit can't be confirmed until its value is decided (founder question C14).")


def default_spend_scope() -> Optional[str]:
    return SPEND_SCOPES[0] if SPEND_SCOPES else None


async def ensure_indexes(db) -> None:
    name = getattr(db, "name", "")
    if name not in _indexed:
        await db[ENTRIES].create_index("source_ref", unique=True, name="trainer_credit_entries_one_per_source",
                                       partialFilterExpression={"source_ref": {"$type": "string"}})
        _indexed.add(name)


async def in_transaction(db, apply):
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    async with await db.client.start_session() as session:
        return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                              write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def issue(db, session, *, barn_id: str, trainer_user_id: str, payer_user_id: str, amount_cents: int,
                source_ref: str, reason: str, at: str, actor_id: Optional[str],
                spend_scope: Optional[str] = None, require_new: bool = False) -> Dict[str, Any]:
    """Add credit to the payer's wallet with this trainer, inside ``session``'s
    transaction. Returns the entry (the existing one when ``source_ref`` was
    already issued, or ``DuplicateSource`` with ``require_new``, for callers whose own
    writes in the transaction must not stand without new credit). The entry keeps
    the trainer's spend scope at issue, so a later change to the setting never widens
    or narrows credit already given; None means it was issued before C14 decided the
    scopes, and the spending slice applies the founder's rule to it."""
    if type(amount_cents) is not int or amount_cents < 0:
        raise ValueError("credit amount must be a whole number of cents, 0 or more")
    prior = await db[ENTRIES].find_one({"source_ref": source_ref}, {"_id": 0}, session=session)
    if prior:
        if require_new:
            raise DuplicateSource(source_ref)
        return prior
    wid = wallet_id(barn_id, trainer_user_id, payer_user_id)
    entry = {"id": str(uuid.uuid4()), "wallet_id": wid, "barn_id": barn_id, "trainer_user_id": trainer_user_id,
             "payer_user_id": payer_user_id, "kind": "issue", "amount_cents": amount_cents,
             "source_ref": source_ref, "reason": reason, "actor_id": actor_id, "at": at,
             "spend_scope": spend_scope if spend_scope in SPEND_SCOPES else None}
    await db[ENTRIES].insert_one(dict(entry), session=session)
    await db[WALLETS].update_one(
        {"_id": wid},
        {"$inc": {"balance_cents": amount_cents, "issued_cents": amount_cents},
         "$set": {"updated_at": at},
         "$setOnInsert": {"barn_id": barn_id, "trainer_user_id": trainer_user_id,
                          "payer_user_id": payer_user_id, "created_at": at}},
        upsert=True, session=session)
    return entry


def owed_notice(*, purchase_id: str, entry: Dict[str, Any], credits: int, package_name: Optional[str]) -> Dict[str, Any]:
    """What a buyer's account-credit notice needs, recorded on the purchase until it is written."""
    return {"entry_id": entry["id"], "purchase_id": purchase_id, "payer_user_id": entry["payer_user_id"],
            "credit_cents": entry["amount_cents"], "credits": int(credits), "package_name": package_name,
            "at": entry["at"]}


def _notice_doc(owed: Dict[str, Any], at: str) -> Dict[str, Any]:
    if owed.get("kind") == CREDITS_REMOVED:
        from core import package_credit_removal
        return package_credit_removal.notice_doc(owed, at)
    cents, credits = owed["credit_cents"], owed["credits"]
    return {
        "id": f"trainer-package-account-credit-{owed['entry_id']}",
        "user_id": owed["payer_user_id"],
        "event_id": owed["entry_id"],
        "event_type": "trainer_package.account_credit",
        "category": "trainer_packages",
        "title": f"Account credit from {owed.get('package_name') or 'a package'}",
        "summary": f"${cents / 100:,.2f} of account credit for {credits} expired lesson credit{'s' if credits != 1 else ''}.",
        "link": f"/billing/trainer-packages/{owed['purchase_id']}",
        "link_label": "View purchase",
        "task_id": None,
        "subject_horse_ids": [],
        "occurred_at": owed.get("at") or at,
        "read_at": None,
        "created_at": at,
    }


def _readable(owed: Any) -> bool:
    if isinstance(owed, dict) and owed.get("kind") == CREDITS_REMOVED:
        from core import package_credit_removal
        return package_credit_removal.notice_readable(owed)
    if isinstance(owed, dict) and "kind" in owed:
        return False  # a kind this module doesn't know is never sent as account credit
    return (isinstance(owed, dict) and all(isinstance(owed.get(k), str) and owed[k]
                                           for k in ("entry_id", "purchase_id", "payer_user_id"))
            and type(owed.get("credit_cents")) is int and type(owed.get("credits")) is int)


async def _write_notice(db, notice: Dict[str, Any]) -> None:
    # Keyed on _id (unique by definition): two racing resends insert one notice.
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.update_one(db, {"_id": notice["id"]}, {"$setOnInsert": notice}, upsert=True)


def _owed_key(owed: Dict[str, Any]) -> str:
    """The field an owed record is keyed on: its correction for a credit removal, else its ledger entry."""
    return "correction_id" if owed.get("kind") == CREDITS_REMOVED else "entry_id"


async def _pull_owed(db, purchase_id: str, owed: Dict[str, Any]) -> None:
    key = _owed_key(owed)
    await db.trainer_package_purchases.update_one({"id": purchase_id}, {"$pull": {NOTICES_OWED: {key: owed[key]}}})


async def send_notice(db, owed: Dict[str, Any], *, at: str) -> bool:
    """Tell the buyer about one issued credit, or one credit removal, once: the notice is keyed on
    the ledger entry (or the removal's correction), so a resend after a lost write never duplicates
    it. Then the purchase's owed record is pulled by that same key. False (logged) when either write fails or the record is unreadable;
    the record stays for the next resend."""
    if not _readable(owed):
        logger.error("a buyer notice owed on a purchase is unreadable and needs review: %r", owed)
        return False
    notice = _notice_doc(owed, at)
    try:
        await _write_notice(db, notice)
        await _pull_owed(db, owed["purchase_id"], owed)
    except Exception:
        logger.exception("trainer package %s: buyer notice for %s not written; it is retried",
                         owed["purchase_id"], owed[_owed_key(owed)])
        return False
    return True


async def resend_owed(db, purchase: Dict[str, Any], *, at: str) -> bool:
    """Send every notice still owed on ``purchase``; True when none is left owed. The purchase
    that holds a record is the one it is pulled from and linked to, whatever the record says."""
    results = [await send_notice(db, {**owed, "purchase_id": purchase["id"]} if isinstance(owed, dict) else owed, at=at)
               for owed in list(purchase.get(NOTICES_OWED) or [])]
    return all(results)


def _wallet_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"wallet_id": row["_id"], "barn_id": row.get("barn_id"), "trainer_user_id": row.get("trainer_user_id"),
            "payer_user_id": row.get("payer_user_id"), "balance_cents": int(row.get("balance_cents") or 0),
            "issued_cents": int(row.get("issued_cents") or 0), "updated_at": row.get("updated_at")}


async def wallets(db, *, trainer_user_id: Optional[str] = None, payer_user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    query = {k: v for k, v in (("trainer_user_id", trainer_user_id), ("payer_user_id", payer_user_id)) if v}
    if not query:
        raise ValueError("a trainer or a payer is required")
    rows = await db[WALLETS].find(query).sort("updated_at", -1).to_list(length=500)
    return [_wallet_view(r) for r in rows]


async def entries(db, wid: str, *, limit: int = 100) -> List[Dict[str, Any]]:
    return await db[ENTRIES].find({"wallet_id": wid}, {"_id": 0}).sort("at", -1).to_list(length=limit)


async def spend_scope(db, trainer_user_id: str) -> Optional[str]:
    """The trainer's chosen scope, or the default; None while C14 is undecided."""
    if not SPEND_SCOPES:
        return None
    row = await db[SETTINGS].find_one({"_id": trainer_user_id}) or {}
    scope = row.get("spend_scope")
    return scope if scope in SPEND_SCOPES else default_spend_scope()


async def set_spend_scope(db, trainer_user_id: str, scope: str, at: str) -> str:
    if not SPEND_SCOPES:
        raise Undecided("What account credit may be spent on is not decided yet (founder question C14).")
    if scope not in SPEND_SCOPES:
        raise ValueError(f"spend scope is one of {', '.join(SPEND_SCOPES)}")
    await db[SETTINGS].update_one({"_id": trainer_user_id}, {"$set": {"spend_scope": scope, "updated_at": at}},
                                  upsert=True)
    return scope
