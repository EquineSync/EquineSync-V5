"""core/provider_payouts.py — payouts from a provider's Connected Account,
as Stripe reports them (FD-2026-09-19-01 slot (d); the tripwire's signal).

Stripe emits ``payout.*`` events on the connected account, so they arrive
through the connected-account endpoint of ``/api/webhook/stripe-provider-payments``
with the ``account`` field naming the account. Each event upserts one row in
``provider_payouts`` keyed by the payout id, resolved to the individual or
practice that owns the account through the KYC target lookup. The row carries
what the tripwire and the admin surface need (status, amounts, dates, failure
code) and never the bank account beyond Stripe's own last-four label.

Nothing here moves money: EquineSync reads payouts, it does not create them
(cutover plan 4.2: payout schedules stay Stripe's default).
"""
from __future__ import annotations

from datetime import datetime, timezone
from pymongo.errors import DuplicateKeyError
from typing import Any, Dict, List, Optional

from core import audit
from core import payout_failure_notice as failure_notice
from core import provider_kyc as kyc

COLLECTION = "provider_payouts"
PAYOUT_EVENT_TYPES = ("payout.created", "payout.updated", "payout.paid", "payout.failed", "payout.canceled")
_TERMINAL = {"paid", "failed", "canceled"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _unix_iso(value: Any) -> Optional[str]:
    try:
        return _iso(datetime.fromtimestamp(int(value), tz=timezone.utc)) if value not in (None, "") else None
    except (TypeError, ValueError, OSError):
        return None


def is_payout_event(event_type: str) -> bool:
    return (event_type or "") in PAYOUT_EVENT_TYPES


def payout_view(row: Dict[str, Any]) -> Dict[str, Any]:
    """The fields a provider or an admin may see; no raw Stripe object."""
    return {k: row.get(k) for k in (
        "id", "account_id", "owner_kind", "owner_id", "status", "amount_cents", "currency", "arrival_date",
        "created", "method", "type", "automatic", "failure_code", "failure_message", "destination_label",
        "last_event_type", "last_event_at", "first_seen_at", "updated_at")}


async def record_payout_event(db, event: Dict[str, Any], *, request=None,
                              now: Optional[datetime] = None, tell: bool = True) -> Optional[Dict[str, Any]]:
    """Upsert the payout row for one ``payout.*`` event and audit it.

    Returns the stored row, or None when the event carries no payout object.
    A terminal status (paid, failed, canceled) is never overwritten by an
    earlier-stage event that arrives late, so out-of-order delivery cannot
    turn a paid payout back into pending.

    With FINANCE_FEATURES=payout_failure_notice, a ``payout.failed`` event
    also tells the payee in the app (core/payout_failure_notice.py), once for
    each payout and person. ``tell=False`` (the operator backfill) records
    quietly.
    """
    event_type = event.get("type") or ""
    obj = (event.get("data") or {}).get("object") or {}
    payout_id = obj.get("id")
    if not is_payout_event(event_type) or not payout_id:
        return None
    current = now or _now()
    account_id = event.get("account") or obj.get("account") or None
    owner_kind = owner_id = None
    resolved = None
    if account_id:
        resolved = await kyc.resolve_account_target(db, {"id": account_id})
        if resolved:
            target, row, _recipients = resolved
            owner_kind, owner_id = target["kind"], row.get("id")

    async def told(stored: Dict[str, Any]) -> Dict[str, Any]:
        """The payee's notice, for a failed payout (FF-33-R007 PR 2). Safe to repeat: each person is told once, and
        once the notices are written the row is marked so a repeat does no more work."""
        if tell and resolved and event_type == "payout.failed" and stored.get("status") == "failed" \
                and not stored.get(failure_notice.DONE_FIELD) and failure_notice.switched_on():
            target, owner, recipients = resolved
            await failure_notice.tell(db, payout=stored, target=target, owner=owner, recipients=recipients,
                                      now=current, request=request)
            mark = {failure_notice.DONE_FIELD: _iso(current)}
            await db[COLLECTION].update_one({"id": stored["id"]}, {"$set": mark})
            return {**stored, **mark}
        return stored
    destination = obj.get("destination")
    destination_label = None
    if isinstance(destination, dict):
        last4 = destination.get("last4")
        destination_label = f"{destination.get('object') or 'account'} ****{last4}" if last4 else None
    incoming_status = obj.get("status")
    existing = await db[COLLECTION].find_one({"id": payout_id}, {"_id": 0})
    if existing and event.get("id") and existing.get("last_event_id") == event.get("id"):
        # F-27-7 (2 Oct 2026): every Connect router records payouts now, and
        # Stripe sends a connected account's payout event to each subscribed
        # endpoint. The same event twice writes nothing and audits nothing. A
        # notice the first delivery did not finish is finished here.
        return await told(existing)
    status = incoming_status
    if existing and existing.get("status") in _TERMINAL and incoming_status not in _TERMINAL:
        status = existing["status"]
    doc = {
        "id": payout_id,
        "account_id": account_id,
        "owner_kind": owner_kind,
        "owner_id": owner_id,
        "status": status,
        "amount_cents": obj.get("amount"),
        "currency": obj.get("currency"),
        "arrival_date": _unix_iso(obj.get("arrival_date")),
        "created": _unix_iso(obj.get("created")),
        "method": obj.get("method"),
        "type": obj.get("type"),
        "automatic": bool(obj.get("automatic")) if obj.get("automatic") is not None else None,
        "failure_code": obj.get("failure_code"),
        "failure_message": obj.get("failure_message"),
        "destination_label": destination_label,
        "last_event_type": event_type,
        "last_event_id": event.get("id"),
        "last_event_at": _iso(current),
        "updated_at": _iso(current),
    }
    if existing:
        await db[COLLECTION].update_one({"id": payout_id}, {"$set": doc})
        stored = {**existing, **doc}
    else:
        stored = {**doc, "first_seen_at": _iso(current)}
        try:
            await db[COLLECTION].insert_one(dict(stored))
        except DuplicateKeyError:
            # Several Connect endpoints may deliver the same payout event at the
            # same moment (Stripe sends a connected account's event to every
            # subscribed endpoint). The unique index on `id` lets one insert
            # win; the others write the same fields onto that row.
            await db[COLLECTION].update_one({"id": payout_id}, {"$set": doc})
            return await told({**stored})
    await audit.record(
        action=f"provider.payout.{event_type.split('.', 1)[1]}", request=request,
        actor_email="stripe-webhook", actor_role="system",
        resource_type="provider_payout", resource_id=payout_id,
        metadata={"account_id": account_id, "owner_kind": owner_kind, "owner_id": owner_id,
                  "status": status, "amount_cents": obj.get("amount"), "currency": obj.get("currency"),
                  "failure_code": obj.get("failure_code"), "automatic": doc["automatic"]},
    )
    return await told(stored)


async def list_payouts(db, account_id: Optional[str], *, limit: int = 100) -> List[Dict[str, Any]]:
    if not account_id:
        return []
    rows = await db[COLLECTION].find({"account_id": account_id}, {"_id": 0}).sort("created", -1).to_list(limit)
    return [payout_view(r) for r in rows]


async def payout_summary(db, account_id: Optional[str]) -> Dict[str, Any]:
    """What the tripwire reads: the first payout Stripe attempted for this
    account and how it ended, the latest one, and counts by status."""
    rows = await list_payouts(db, account_id, limit=1000) if account_id else []
    by_created = sorted(rows, key=lambda r: (r.get("created") or "", r.get("first_seen_at") or ""))
    counts: Dict[str, int] = {}
    for r in rows:
        counts[r.get("status") or "unknown"] = counts.get(r.get("status") or "unknown", 0) + 1
    first = by_created[0] if by_created else None
    last = by_created[-1] if by_created else None
    return {
        "count": len(rows),
        "counts_by_status": counts,
        "first": first,
        "last": last,
        "first_payout_failed": bool(first and first.get("status") == "failed"),
        "any_failed": counts.get("failed", 0) > 0,
    }


def payouts_from_listing(listing: Any) -> List[Dict[str, Any]]:
    raw = listing.get("data") if isinstance(listing, dict) else getattr(listing, "data", None)
    return [item if isinstance(item, dict) else item.to_dict() for item in (raw or [])]


async def record_listed_payouts(db, account_id: str, payout_objects: List[Dict[str, Any]], *, request=None) -> List[Dict[str, Any]]:
    """Record payouts read from Stripe (the operator backfill, F-25-10) through
    the webhook's own recorder. The synthetic event id makes a second run a
    no-op. Nobody is told of a failure read back this way."""
    recorded = []
    for obj in payout_objects:
        status = obj.get("status") or "updated"
        event_type = {"paid": "payout.paid", "failed": "payout.failed", "canceled": "payout.canceled"}.get(status, "payout.updated")
        row = await record_payout_event(db, {
            "id": f"backfill:{obj.get('id')}:{status}", "type": event_type, "account": account_id,
            "data": {"object": obj},
        }, request=request, tell=False)   # old payouts read back: nobody is told (FF-33-R007 PR 2)
        if row:
            recorded.append({"id": row.get("id"), "status": row.get("status"), "amount_cents": row.get("amount_cents"),
                             "arrival_date": row.get("arrival_date")})
    return recorded

