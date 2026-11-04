"""Referral codes and the retained-payment trigger (FF-27-R006), behind PROVIDER_FEATURES=referrals.

Founder rows A26 and B19 (27 Oct 2026), with Finance's half in
core/referral_credit.py (``grant``, behind FINANCE_FEATURES=referral_credit)
and core/subscription_payment_ledger.py (``retained_payment``):

* a person gets one referral code; veterinarians are excluded until the state
  check (A26), and minors get none;
* the account's own founder claims a code once for it, within CLAIM_DAYS of
  opening it: a barn's creator (barns.created_by) from their home barn, or a
  trainer from their own private workspace (where their subscription lives),
  or a new non-vet provider from their own billing workspace (founder P1b,
  27 Oct 2026: the same months, as free subscription time, never cash).
  Never the active barn a member is working in. Nobody refers themselves, a
  barn they belong to, or a barn whose referrer belongs to it; a referral never
  grants access or changes a role;
* the trigger: once ``retained_payment(account_id=…, min_days=60)`` says the
  new account has paid continuously for 60 days with no refund, chargeback or
  cancellation, it asks Finance to ``grant`` each side once (the referrer's
  months depend on whether a barn, a trainer or a provider was referred; Finance keeps the
  counter for the 10th-referral milestone). The vet exclusion is checked again
  here. A held, off or in-flight answer is retried on a later pass with the
  same referral id; Finance never grants twice.

The trigger reads only Finance's helpers, never Stripe or RevenueCat.
"""
from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import provider_features
from core import referral_credit
from core import subscription_payment_ledger as ledger
from core.barn_joining import in_private_workspace
from core.billing_access import is_minor_account
from core.billing_workspace import personal_workspace_id
from core.provider_access import is_provider_user

FEATURE = "referrals"
CODES = "referral_codes"
REFERRALS = "referrals"
CLAIM_DAYS = 30
MIN_DAYS = 60
EXPIRE_DAYS = 180   # a referral that never qualifies is closed after this (a default for the founder)
TRAINER_ROLES = ("trainer",)
PENDING, CREDITED, VOID = "pending", "credited", "void"
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O or 1/I


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def ensure_indexes(db) -> None:
    await db[CODES].create_index("code", unique=True, name="referral_codes_code")
    await db[CODES].create_index("owner_user_id", unique=True, name="referral_codes_one_per_person")
    await db[REFERRALS].create_index("id", unique=True, name="referrals_id")
    await db[REFERRALS].create_index("referred_account_id", unique=True, name="referrals_one_per_account")
    await db[REFERRALS].create_index([("referrer_user_id", 1), ("created_at", -1)], name="referrals_by_referrer")
    await db[REFERRALS].create_index([("status", 1), ("created_at", 1)], name="referrals_by_status")


def _excluded(user: Dict[str, Any]) -> Optional[str]:
    if referral_credit.is_veterinarian(user):
        return "Veterinarians cannot take part in referrals yet."
    if is_minor_account(user):
        return "Referral codes are for adults."
    return None


async def my_code(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """The person's referral code, created on first ask."""
    stored = await db.users.find_one({"id": user.get("id")}, {"_id": 0}) or {}
    why = _excluded(user) or _excluded(stored)   # an active-barn role never lifts the person's own exclusion
    if why:
        raise HTTPException(403, why)
    await ensure_indexes(db)
    existing = await db[CODES].find_one({"owner_user_id": user["id"]}, {"_id": 0})
    if existing:
        return existing
    for _ in range(5):
        row = {"code": "".join(secrets.choice(_ALPHABET) for _ in range(8)), "owner_user_id": user["id"],
               "created_at": _now().isoformat()}
        try:
            await db[CODES].insert_one(dict(row))
            return row
        except DuplicateKeyError:
            existing = await db[CODES].find_one({"owner_user_id": user["id"]}, {"_id": 0})
            if existing:   # a concurrent first ask made it
                return existing
    raise HTTPException(503, "Could not make a code; try again.")


def _when(value: Any) -> Optional[datetime]:
    try:
        out = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return out if out and out.tzinfo else None


async def _own_account(db, me: Dict[str, Any]) -> tuple:
    """(kind, account_id, opened_at) for the account this person founded, from their stored home
    record (never the active barn of a request): a barn they created, or a trainer's own workspace."""
    home = me.get("barn_id")
    barn = await db.barns.find_one({"id": home}, {"_id": 0, "created_by": 1, "created_at": 1}) if home else None
    if barn and barn.get("created_by") == me.get("id"):
        return "barn", home, _when(barn.get("created_at"))
    if (me.get("role") or "").strip().lower() in TRAINER_ROLES and in_private_workspace(me):
        return "trainer", home, _when(me.get("created_at"))
    if is_provider_user(me):   # a provider's plan bills their own workspace (routes/subscriptions.PERSONAL_TIERS)
        return "provider", personal_workspace_id(me), _when(me.get("created_at"))
    return None, None, None


async def claim(db, user: Dict[str, Any], code: Any) -> Dict[str, Any]:
    """The founder of a new barn, a new trainer or a new non-vet provider names who referred their account."""
    me = await db.users.find_one({"id": user.get("id")}, {"_id": 0}) or {}
    kind, account_id, opened = await _own_account(db, me)
    if not kind or not account_id:
        raise HTTPException(403, "The person who opened a barn, a trainer in their own workspace, or a new "
                                 "provider claims a referral for their account.")
    why = _excluded(me)
    if why:
        raise HTTPException(403, why)
    if not isinstance(code, str) or not code.strip():
        raise HTTPException(422, "code is required.")
    row = await db[CODES].find_one({"code": code.strip().upper()}, {"_id": 0})
    if not row:
        raise HTTPException(404, "That referral code was not found.")
    referrer = await db.users.find_one({"id": row["owner_user_id"]}, {"_id": 0})
    member = referrer and await db.account_memberships.find_one(
        {"user_id": referrer["id"], "membership_status": "active",
         "$or": [{"barn_id": account_id}, {"account_id": account_id}]}, {"_id": 0, "id": 1})
    if not referrer or referrer["id"] == me.get("id") or referrer.get("barn_id") == account_id or member:
        raise HTTPException(409, "A referral comes from someone outside your own account.")
    if _excluded(referrer):
        raise HTTPException(409, "That code cannot be used.")
    if not opened or _now() - opened > timedelta(days=CLAIM_DAYS):
        raise HTTPException(409, f"A referral is claimed within {CLAIM_DAYS} days of opening the account.")
    referral = {"id": f"ref_{uuid.uuid4().hex[:24]}", "code": row["code"], "referrer_user_id": referrer["id"],
                "referred_user_id": me["id"], "referred_account_id": account_id, "referred_kind": kind,
                "status": PENDING, "receipts": {}, "checked_at": None, "created_at": _now().isoformat()}
    await ensure_indexes(db)
    try:
        await db[REFERRALS].insert_one(dict(referral))
    except DuplicateKeyError:
        raise HTTPException(409, "This account already has a referral on record.") from None
    return _view(referral, "referee")


async def offers(db, user: Dict[str, Any]) -> Dict[str, bool]:
    """What the account page may offer this person. It reads only, so opening the page makes no code; ``claim`` and
    ``my_code`` still decide for themselves."""
    me = await db.users.find_one({"id": user.get("id")}, {"_id": 0}) or {}
    can_refer = not (_excluded(user) or _excluded(me))   # as my_code decides
    kind, account_id, opened = await _own_account(db, me)
    can_claim = bool(not _excluded(me) and kind and account_id and opened
                     and _now() - opened <= timedelta(days=CLAIM_DAYS))   # as claim decides
    if can_claim:
        can_claim = not await db[REFERRALS].find_one({"referred_account_id": account_id}, {"_id": 0, "id": 1})
    return {"can_refer": can_refer, "can_claim": can_claim}


def _view(row: Dict[str, Any], side: Optional[str] = None) -> Dict[str, Any]:
    keys = ("id", "referred_kind", "status", "created_at", "credited_at")
    mine = ((row.get("receipts") or {}).get(side) or {}).get("state") if side else None
    return {**{k: row.get(k) for k in keys}, "your_credit": mine}


async def mine(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Referrals the person made (no referred identities) and the one made for their account."""
    uid = user.get("id")
    rows = await db[REFERRALS].find({"$or": [{"referrer_user_id": uid}, {"referred_user_id": uid}]},
                                    {"_id": 0}).sort("created_at", -1).to_list(500)
    out = []
    for r in rows:
        side = "referrer" if r["referrer_user_id"] == uid else "referee"
        out.append({**_view(r, side), "you_are": side})   # only this person's own credit state
    return out


async def run(db, now: Optional[datetime] = None) -> Dict[str, int]:
    """One trigger pass over waiting referrals."""
    current = now or _now()
    counts = {"checked": 0, "not_yet": 0, "credited": 0, "retry": 0, "void": 0, "expired": 0, "error": 0}
    # Least recently checked first, so a referral that keeps failing never starves newer ones.
    rows = await db[REFERRALS].find({"status": PENDING}, {"_id": 0}).sort([("checked_at", 1), ("created_at", 1)]) \
        .to_list(1000)
    for row in rows:
        counts["checked"] += 1
        try:
            counts[await _one(db, row, current)] += 1
        except Exception:   # one referral's failure is recorded and the pass carries on
            await db[REFERRALS].update_one({"id": row["id"], "status": PENDING},
                                           {"$set": {"checked_at": current.isoformat(), "last_error_at":
                                                     current.isoformat()}})
            counts["error"] += 1
    return counts


async def _one(db, row: Dict[str, Any], current: datetime) -> str:
    receipts = dict(row.get("receipts") or {})
    any_final = any((v or {}).get("state") in referral_credit.FINAL for v in receipts.values())
    referrer = await db.users.find_one({"id": row["referrer_user_id"]}, {"_id": 0})
    if (not referrer or _excluded(referrer)) and not any_final:
        await db[REFERRALS].update_one({"id": row["id"], "status": PENDING}, {"$set": {
            "status": VOID, "void_reason": "referrer_excluded_or_gone", "checked_at": current.isoformat()}})
        return "void"
    paid = await ledger.retained_payment(db, account_id=row["referred_account_id"], min_days=MIN_DAYS, now=current)
    if not paid.get("eligible") and not any_final:   # until a credit is actually given, keep checking
        created = _when(row.get("created_at"))
        if created and current - created > timedelta(days=EXPIRE_DAYS):
            await db[REFERRALS].update_one({"id": row["id"], "status": PENDING}, {"$set": {
                "status": VOID, "void_reason": "never_qualified", "checked_at": current.isoformat()}})
            return "expired"
        await db[REFERRALS].update_one({"id": row["id"], "status": PENDING},
                                       {"$set": {"checked_at": current.isoformat()}})
        return "not_yet"
    for role, person in (("referrer", row["referrer_user_id"]), ("referee", row["referred_user_id"])):
        if (receipts.get(role) or {}).get("state") in referral_credit.FINAL:
            continue
        if role == "referrer" and (not referrer or _excluded(referrer)):
            continue   # the referrer can no longer take part; the referee still gets theirs
        got = await referral_credit.grant(db, referral_id=row["id"], beneficiary_user_id=person,
                                          beneficiary_role=role, referred_kind=row["referred_kind"],
                                          reason_ref=f"referral:{row['id']}")
        receipts[role] = {"state": (got or {}).get("state"), "at": current.isoformat()}
    sides = ("referee",) if not referrer or _excluded(referrer) else ("referrer", "referee")
    done = all((receipts.get(r) or {}).get("state") in referral_credit.FINAL for r in sides)
    update: Dict[str, Any] = {"receipts": receipts, "checked_at": current.isoformat(),
                              "qualified_at": row.get("qualified_at") or current.isoformat()}
    if done:
        update.update({"status": CREDITED, "credited_at": current.isoformat()})
    await db[REFERRALS].update_one({"id": row["id"], "status": PENDING}, {"$set": update})
    return "credited" if done else "retry"
