"""Per-payment facts for subscriptions, from both billing sources.

FD-2026-09-20-24 asked engineering to flag any product change the referral
trigger needs; this is it. Subscription rows hold only current state, so
"60 days of continuous paid membership with no refund, chargeback or
cancellation" (founder row B19, 27 Oct 2026) had nothing to read. Each fact is
recorded once under a stable key, so a webhook replay or a resync records
nothing new:

- Stripe: ``invoice.paid`` with money collected is ``paid``; a reinstatement
  fee paid on a Checkout of its own is ``fee_paid`` (a fee is not membership,
  so ``retained_payment`` reads past it); ``charge.refunded`` is ``refunded``; ``charge.dispute.created`` is
  ``disputed`` and ``charge.dispute.closed`` is ``dispute_closed``; a
  cancellation (scheduled or immediate) is ``canceled``.
- Store (RevenueCat): a purchase or renewal outside a trial is ``paid``; a
  cancellation for a refund is ``refunded``; any other cancellation or an
  expiration is ``canceled``; a billing issue is ``payment_failed``.

``retained_payment`` reads these facts plus the account's current
subscription. A cancellation that was later undone still restarts the 60 days:
the founder's words are "no refund, chargeback or cancellation in that time".
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from pymongo.errors import DuplicateKeyError

COLLECTION = 'subscription_payment_ledger'
SOURCE_STRIPE = 'stripe'
SOURCE_STORE = 'store'
KIND_PAID = 'paid'
KIND_FEE_PAID = 'fee_paid'
KIND_REFUNDED = 'refunded'
KIND_DISPUTED = 'disputed'
KIND_DISPUTE_CLOSED = 'dispute_closed'
KIND_CANCELED = 'canceled'
KIND_PAYMENT_FAILED = 'payment_failed'
# Facts that end a run of continuous paid membership.
DISRUPTIONS = frozenset({KIND_REFUNDED, KIND_DISPUTED, KIND_CANCELED})
ACTIVE_STATUSES = frozenset({'active'})
DEFAULT_MIN_DAYS = 60

_indexed = False


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


async def _ensure_indexes(db) -> None:
    global _indexed
    if not _indexed:
        await getattr(db, COLLECTION).create_index([('account_id', 1), ('at', 1)], name='spl_account_at')
        _indexed = True


async def record(db, *, key: str, account_id: str, source: str, kind: str, at: Optional[str],
                 amount_cents: Optional[int] = None, refs: Optional[Dict[str, Any]] = None) -> bool:
    """Record one fact; True when new, False when ``key`` was already seen."""
    await _ensure_indexes(db)
    row = {'_id': key, 'account_id': account_id, 'source': source, 'kind': kind,
           'at': at or _iso(datetime.now(timezone.utc)), 'amount_cents': amount_cents,
           'refs': refs or {}, 'recorded_at': _iso(datetime.now(timezone.utc))}
    try:
        await getattr(db, COLLECTION).insert_one(row)
    except DuplicateKeyError:
        return False
    return True


async def _membership_active(db, account_id: str) -> bool:
    """A current, paid subscription that is not set to end."""
    rows = await db.subscriptions.find({'barn_id': account_id}, {'_id': 0, 'status': 1, 'cancel_at_period_end': 1}
                                       ).to_list(length=None)
    return any(r.get('status') in ACTIVE_STATUSES and not r.get('cancel_at_period_end') for r in rows)


async def retained_payment(db, *, account_id: str, min_days: int = DEFAULT_MIN_DAYS,
                           now: Optional[datetime] = None) -> Dict[str, Any]:
    """Whether ``account_id`` has paid continuously for ``min_days``.

    A membership run starts at its first payment after the subscription last
    ended (a fact marked terminal: deleted, expired, paused, unpaid, or a
    store refund that ends access). A refund, dispute or
    cancellation inside the run restarts it from that moment, while the
    membership carries on; a prepaid six-month or annual plan does not wait
    for its next renewal. Eligible needs the run to be at least ``min_days``
    long and the subscription to be active and not ending now. ``reversed``
    is True when a disruption falls inside the last ``min_days``. A refund or
    chargeback of a reinstatement fee (``dunning_fee_for`` in its refs) is none: a
    fee isn't membership, so reversing one says nothing about it (#960, lead
    ruling; the founder may change it)."""
    now = now or datetime.now(timezone.utc)
    rows = await getattr(db, COLLECTION).find({'account_id': account_id}, {'_id': 0, 'kind': 1, 'at': 1, 'source': 1, 'refs': 1}
                                              ).sort('at', 1).to_list(length=None)
    # Any fact that ended the membership: a deletion, an expiration, a pause,
    # an unpaid lapse, or a store refund that ends access at once.
    ended = max((r['at'] for r in rows if (r.get('refs') or {}).get('terminal')), default=None)
    first = next((r for r in rows if r['kind'] == KIND_PAID and (ended is None or r['at'] > ended)), None)
    last_disruption = max((r['at'] for r in rows if r['kind'] in DISRUPTIONS
                           and not (r.get('refs') or {}).get('dunning_fee_for')), default=None)
    settled_since = None
    if first:
        settled_since = max(first['at'], last_disruption) if last_disruption else first['at']
    window_start = _iso(now - timedelta(days=min_days))
    reversed_ = bool(last_disruption and last_disruption > window_start)
    active = await _membership_active(db, account_id)
    eligible = bool(settled_since and active and settled_since <= window_start)
    return {'eligible': eligible, 'settled_since': settled_since, 'reversed': reversed_,
            'source': first['source'] if first else None, 'min_days': min_days}
