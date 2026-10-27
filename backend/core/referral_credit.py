"""Referral credits, per billing source (FF-27-R006; FD-2026-09-20-24).

Providers owns referral codes and the 60-day trigger (behind
``PROVIDER_FEATURES=referrals``); the trigger calls ``grant`` for each side
once ``core.subscription_payment_ledger.retained_payment`` says the new
member qualifies. Finance owns the amount and how it is paid, behind
``FINANCE_FEATURES=referral_credit``.

Terms, founder row B19 (27 Oct 2026), counted in months of the beneficiary's
own plan:

- the referrer earns 1 month per barn and 2 months per trainer they bring in;
- each new barn or trainer gets 1 free month;
- at the referrer's 10th paid referral their credit becomes 12 months in
  total, counting months already earned, once; after that each referral earns
  its normal 1 or 2 months again;
- a provider referral earns the same months, non-cash; veterinarians stay
  excluded until the state check (A26).

A credit is money off, never access: no entitlement or role changes here.
Web subscriptions get a Stripe customer-balance credit worth that many months
at the plan's monthly price. An account credit cannot apply to an Apple or
Google subscription (FD-24), so a store subscription gets a receipt owed as a
store promotional offer; issuing it waits for offers configured in App Store
Connect and Play and the RevenueCat credentials.

One receipt per referral and side (``referral_credit_receipts``). A held
receipt is kept and a retry with the same ``referral_id`` updates it; a
granted one is returned as it is. Each referrer credit gets its ordinal from
a per-referrer counter that moves only when a credit is claimed, so two
trigger passes can never both hold the 10th.
"""
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from pymongo import ReturnDocument

from core import finance_features
from core.entitlements import plan_by_code
from core.stripe_client import stripe_api_key, stripe_client, stripe_env_flag_enabled, stripe_key_mode

RECEIPTS = 'referral_credit_receipts'
COUNTERS = 'referral_credit_counters'
TERMS = {
    'version': 'B19-2026-10-27',
    'referrer_months': {'barn': 1, 'trainer': 2},
    'referee_months': 1,
    'milestone_ordinal': 10,
    'milestone_total_months': 12,
}
ROLES = frozenset({'referrer', 'referee'})
REFERRED_KINDS = frozenset({'barn', 'trainer'})
EXCLUDED_ROLES = frozenset({'veterinarian'})
CURRENT_STATUSES = ('active', 'trialing', 'past_due')
LIVE_FLAG = 'STRIPE_LIVE_REFERRAL_CREDIT_ENABLED'
TEST_KEY_MODES = frozenset({'restricted_test', 'secret_test'})

STATE_OFF = 'off'
STATE_GRANTED = 'granted'
STATE_STORE_OFFER_OWED = 'store_offer_owed'
HELD = ('held_no_billing_source', 'held_excluded_role', 'held_ordinal_mismatch', 'held_live_not_enabled',
        'held_no_plan_price', 'held_provider_error')
FINAL = (STATE_GRANTED, STATE_STORE_OFFER_OWED)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def enabled(env=None) -> bool:
    return finance_features.enabled(finance_features.REFERRAL_CREDIT, env)


def receipt_id(referral_id: str, beneficiary_role: str) -> str:
    return f'{referral_id}:{beneficiary_role}'


async def _billing_source(db, user_id: str) -> Optional[Dict[str, Any]]:
    """The subscription this person pays for now: web first, then store."""
    rows = await db.subscriptions.find({'owner_user_id': user_id, 'status': {'$in': list(CURRENT_STATUSES)}},
                                       {'_id': 0}).to_list(length=None)
    web = [r for r in rows if r.get('stripe_customer_id') and not str(r.get('id') or '').startswith('store_')]
    store = [r for r in rows if str(r.get('id') or '').startswith('store_')]
    return (web or store or [None])[0]


async def _hold(db, rid: str, base: Dict[str, Any], state: str, **extra) -> Dict[str, Any]:
    await db[RECEIPTS].update_one({'_id': rid, 'state': {'$nin': list(FINAL)}},
                                  {'$set': {**base, **extra, 'state': state, 'updated_at': _now()},
                                   '$setOnInsert': {'created_at': _now()}}, upsert=True)
    return await db[RECEIPTS].find_one({'_id': rid}, {'_id': 0})


async def _months_granted_before(db, referrer_id: str, ordinal: int) -> int:
    rows = await db[RECEIPTS].find({'beneficiary_user_id': referrer_id, 'beneficiary_role': 'referrer',
                                    'ordinal': {'$lt': ordinal}}, {'_id': 0, 'months': 1}).to_list(length=None)
    return sum(int(r.get('months') or 0) for r in rows)


async def _claim_ordinal(db, rid: str, referrer_id: str) -> int:
    """A stable ordinal for this referral: reused on a retry, else the next."""
    existing = await db[RECEIPTS].find_one({'_id': rid}, {'_id': 0, 'ordinal': 1})
    if existing and existing.get('ordinal'):
        return int(existing['ordinal'])
    counter = await db[COUNTERS].find_one_and_update({'_id': referrer_id}, {'$inc': {'claimed': 1}},
                                                     upsert=True, return_document=ReturnDocument.AFTER)
    ordinal = int(counter['claimed'])
    await db[RECEIPTS].update_one({'_id': rid}, {'$set': {'ordinal': ordinal}, '$setOnInsert': {'created_at': _now()}}, upsert=True)
    return ordinal


def _stripe_credit(customer_id: str, amount_cents: int, currency: str, rid: str, months: int) -> Dict[str, Any]:
    client = stripe_client()
    txn = client.v1.customers.balance_transactions.create(
        customer_id,
        params={'amount': -abs(int(amount_cents)), 'currency': currency or 'usd',
                'description': f'EquineSync referral credit: {months} month(s)',
                'metadata': {'equinesync_referral_receipt': rid, 'equinesync_referral_terms': TERMS['version']}},
        options={'idempotency_key': f'referral-credit:{rid}'})
    return txn if isinstance(txn, dict) else (txn.to_dict() if hasattr(txn, 'to_dict') else dict(txn))


async def grant(db, *, referral_id: str, beneficiary_user_id: str, beneficiary_role: str, referred_kind: str,
                reason_ref: Optional[str] = None, expected_ordinal: Optional[int] = None) -> Dict[str, Any]:
    """Pay one side of one referral, once. Returns the receipt (``state`` says
    granted, store_offer_owed, off, or which hold applies)."""
    if beneficiary_role not in ROLES or referred_kind not in REFERRED_KINDS:
        raise ValueError('beneficiary_role must be referrer or referee; referred_kind barn or trainer')
    if not enabled():
        return {'state': STATE_OFF}
    rid = receipt_id(referral_id, beneficiary_role)
    prior = await db[RECEIPTS].find_one({'_id': rid}, {'_id': 0})
    if prior and prior.get('state') in FINAL:
        return prior
    base = {'referral_id': referral_id, 'beneficiary_user_id': beneficiary_user_id, 'beneficiary_role': beneficiary_role,
            'referred_kind': referred_kind, 'reason_ref': reason_ref, 'terms_version': TERMS['version']}
    person = await db.users.find_one({'id': beneficiary_user_id}, {'_id': 0, 'role': 1})
    if (person or {}).get('role') in EXCLUDED_ROLES:
        return await _hold(db, rid, base, 'held_excluded_role')
    source = await _billing_source(db, beneficiary_user_id)
    if not source:
        return await _hold(db, rid, base, 'held_no_billing_source')

    months = TERMS['referee_months'] if beneficiary_role == 'referee' else TERMS['referrer_months'][referred_kind]
    ordinal = None
    milestone = None
    if beneficiary_role == 'referrer':
        ordinal = await _claim_ordinal(db, rid, beneficiary_user_id)
        if expected_ordinal is not None and expected_ordinal != ordinal:
            return await _hold(db, rid, base, 'held_ordinal_mismatch', ordinal=ordinal, expected_ordinal=expected_ordinal)
        if ordinal == TERMS['milestone_ordinal']:
            earned = await _months_granted_before(db, beneficiary_user_id, ordinal)
            months = max(months, TERMS['milestone_total_months'] - earned)
            milestone = TERMS['milestone_ordinal']
    claim = {**base, 'months': months, 'ordinal': ordinal, 'milestone': milestone,
             'subscription_id': source.get('id')}

    if str(source.get('id') or '').startswith('store_'):
        return await _hold(db, rid, claim, STATE_STORE_OFFER_OWED, source='store')

    monthly = int(plan_by_code(source.get('plan_tier_code')).get('monthly_price_cents') or 0)
    if monthly <= 0:
        return await _hold(db, rid, claim, 'held_no_plan_price', source='stripe')
    # Any key that is not a test key needs its own live switch (fail closed).
    if stripe_key_mode(stripe_api_key()) not in TEST_KEY_MODES and not stripe_env_flag_enabled(LIVE_FLAG):
        return await _hold(db, rid, claim, 'held_live_not_enabled', source='stripe')
    amount = months * monthly
    try:
        txn = _stripe_credit(source['stripe_customer_id'], amount, source.get('currency') or 'usd', rid, months)
    except Exception as exc:  # retried on the trigger's next pass, same idempotency key
        return await _hold(db, rid, claim, 'held_provider_error', source='stripe', error_class=type(exc).__name__)
    await db[RECEIPTS].update_one({'_id': rid}, {'$set': {**claim, 'state': STATE_GRANTED, 'source': 'stripe',
                                                          'amount_cents': amount, 'monthly_price_cents': monthly,
                                                          'stripe_customer_balance_transaction_id': txn.get('id'),
                                                          'granted_at': _now(), 'updated_at': _now()},
                                                 '$setOnInsert': {'created_at': _now()}}, upsert=True)
    return await db[RECEIPTS].find_one({'_id': rid}, {'_id': 0})
