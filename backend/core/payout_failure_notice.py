"""FF-33-R007 PR 2 (item 17 on #1670): a failed payout tells the payee in the app and is listed for support.

Q13 on #1670 (7093829558): "an in-app notice to the payee, plus an admin alert". New charges are not blocked: checkout
already refuses while Stripe has payouts disabled (core/provider_kyc.checkout_block_reason), and nothing here reads or
changes that. Behind FINANCE_FEATURES=payout_failure_notice (core/finance_features.py); off, nothing here runs.

- Who is told: the people the step-up notice tells (core/provider_kyc.recipients_for): the provider, the practice's
  representative (or else its owners), the barn's admins, owners and managers. Only Stripe's ``payout.failed`` event
  tells (core/provider_payouts.record_payout_event); an operator's backfill of old payouts records them quietly.
- Once for each payout and person: the row's id names both (``notice_id``) and is written by an upsert that only
  inserts, so a delivery to each of the three Connect webhooks, Stripe's retries and two deliveries at once all leave
  one row. A delivery interrupted after the payout was stored is finished by Stripe's retry of the same event.
- A ``billing`` notice, so C77's account-and-billing rule (core/in_app_notices.ACCOUNT_AND_BILLING_CATEGORIES) applies.
- The alert (``ALERT_KEY``, read by routes/admin_portal/alerts.py) lists each payee account with a failed payout newer
  than its last paid one, so it ends by itself once a later payout is paid. Its rows are read as they are; nothing is
  stored for it.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional

from pymongo.errors import DuplicateKeyError

from core import audit
from core import finance_features

COLLECTION = "provider_payouts"           # core/provider_payouts.COLLECTION (not imported: that module imports this one)
EVENT_TYPE = "provider.payout.failed"
CATEGORY = "billing"
TITLE = "Payout Failed"
ALERT_KEY = "provider_payout_failed"
ALERT_LIMIT = 500
# The kinds of destination Stripe pays out to, in the payee's words. Any other kind is not named.
DESTINATIONS = {"bank_account": "bank account", "card": "debit card"}


def switched_on() -> bool:
    return finance_features.enabled(finance_features.PAYOUT_FAILURE_NOTICE)


def money(cents: Any, currency: Any) -> Optional[str]:
    """``$1,200.00`` for dollars; any other currency as ``9.90 EUR``. None when Stripe gave no whole amount."""
    if not isinstance(cents, int) or isinstance(cents, bool):
        return None
    figure = f"{Decimal(cents) / 100:,.2f}"
    code = currency.lower() if isinstance(currency, str) and currency else "usd"
    return f"${figure}" if code == "usd" else f"{figure} {code.upper()}"


def sent_to(destination: Any) -> str:
    """`` to the bank account ending in 6789``, from Stripe's expanded destination; nothing when Stripe sent only an id
    or a kind this does not name (no Stripe id is ever shown)."""
    if not isinstance(destination, Mapping):
        return ""
    kind, last4 = DESTINATIONS.get(destination.get("object")), destination.get("last4")
    if not kind or not isinstance(last4, str) or not last4.isdigit():
        return ""
    return f" to the {kind} ending in {last4}"


def words(*, amount: Optional[str], destination: Any, where: str, name: Optional[str] = None) -> str:
    """The notice's one sentence. ``where`` is the page the step-up notice names (provider_kyc's targets); ``name``
    is the practice's or barn's, as the step-up notice prefixes it."""
    prefix = f"{name}: " if name else ""
    of_amount = f" of {amount}" if amount else ""
    return (f"{prefix}Stripe could not send a payout{of_amount}{sent_to(destination)}. "
            f"Open {where} to check your payout details.")


def notice_id(payout_id: str, user_id: str) -> str:
    return f"payout-failed:{payout_id}:{user_id}"


async def tell(db, *, payout: Mapping[str, Any], destination: Any, target: Mapping[str, Any], owner: Mapping[str, Any],
               recipients: List[Mapping[str, Any]], now: datetime, request=None) -> int:
    """Write the notice for this failed payout to each recipient who does not have it yet. Returns how many were
    written now; the payout's audit row names them."""
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    name = owner.get("name") if target.get("kind") in ("practice", "barn") else None
    summary = words(amount=money(payout.get("amount_cents"), payout.get("currency")), destination=destination,
                    where=target["where"], name=name)
    at = now.isoformat()
    written: List[str] = []
    for person in recipients:
        user_id = person.get("id")
        if not isinstance(user_id, str) or not user_id:
            continue
        row = {"id": notice_id(payout["id"], user_id), "user_id": user_id, "event_id": payout["id"],
               "event_type": EVENT_TYPE, "category": CATEGORY, "title": TITLE, "summary": summary, "task_id": None,
               "subject_horse_ids": [], "occurred_at": at, "read_at": None, "created_at": at}
        try:
            result = await in_app_notices.update_one(db, {"id": row["id"]}, {"$setOnInsert": row}, upsert=True)
        except DuplicateKeyError:
            continue          # another delivery of the same event wrote it at the same moment
        if getattr(result, "upserted_id", None) is not None:
            written.append(user_id)
    if written:
        await audit.record(
            action="provider.payout.failure_notice", actor_email="stripe-webhook", actor_role="system",
            barn_id=owner.get("id") if target.get("kind") == "barn" else None, request=request,
            resource_type="provider_payout", resource_id=payout["id"],
            metadata={"owner_kind": target.get("kind"), "owner_id": owner.get("id"), "recipient_user_ids": written},
        )
    return len(written)


def _when(row: Mapping[str, Any]) -> str:
    return row.get("created") or row.get("first_seen_at") or ""


async def failing_payees(db, *, limit: int = ALERT_LIMIT) -> List[Dict[str, Any]]:
    """Each payee account with a failed payout newer than its last paid one, oldest failure first: who owns it, how
    many such failures and when the first and last were made. Accounts no payee owns are left out (nothing could name
    them: no Stripe id is shown)."""
    accounts = await db[COLLECTION].distinct("account_id", {"status": "failed", "owner_id": {"$ne": None}})
    found: List[Dict[str, Any]] = []
    for account_id in accounts:
        if not account_id:
            continue
        last_paid = await db[COLLECTION].find_one({"account_id": account_id, "status": "paid"},
                                                  {"_id": 0, "created": 1, "first_seen_at": 1},
                                                  sort=[("created", -1), ("first_seen_at", -1)])
        rows = await db[COLLECTION].find(
            {"account_id": account_id, "status": "failed", "owner_id": {"$ne": None}},
            {"_id": 0, "id": 1, "created": 1, "first_seen_at": 1, "owner_kind": 1, "owner_id": 1},
        ).to_list(1000)
        since = _when(last_paid) if last_paid else ""
        failures = sorted((row for row in rows if _when(row) > since), key=_when)
        if not failures:
            continue
        newest = failures[-1]
        found.append({"account_id": account_id, "owner_kind": newest.get("owner_kind"),
                      "owner_id": newest.get("owner_id"), "count": len(failures),
                      "payout_ids": [row["id"] for row in failures],
                      "oldest_at": _when(failures[0]), "newest_at": _when(newest)})
    found.sort(key=lambda item: item["oldest_at"])
    return found[:limit]


def alert_place(found: Mapping[str, Any]) -> Dict[str, Any]:
    """Where support finds the payee: a barn by its name on the row, a provider or practice by its record."""
    kind, owner_id = found.get("owner_kind"), found.get("owner_id")
    if kind == "barn":
        return {"facility_id": owner_id, "drill_in": None}
    return {"facility_id": None, "drill_in": {"kind": "user" if kind == "individual" else kind, "admin_ref": owner_id}}
