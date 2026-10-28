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
  excluded until the state check (A26). Founder P1b (27 Oct 2026): a new
  non-vet provider brought in is a referred ``provider``; its referrer months
  are PROVIDER_REFERRER_MONTHS (1, as for a barn; founder answer 27 Oct), and
  the new provider gets 1 free month like everyone else. A provider referral
  takes no milestone ordinal: the 10th-referral top-up counts barns and
  trainers only (MILESTONE_KINDS), since the founder row does not extend it.

A credit is money off, never access: no entitlement or role changes here.
Web subscriptions get a Stripe customer-balance credit worth that many months
at the plan's monthly price. An account credit cannot apply to an Apple or
Google subscription (FD-24), so a store subscription gets a receipt owed as a
store promotional offer; issuing it waits for offers configured in App Store
Connect and Play and the RevenueCat credentials.

One receipt per referral and side (``referral_credit_receipts``). A held
receipt is kept and a retry with the same ``referral_id`` updates it; a
granted one is returned as it is. Each referrer credit gets its ordinal from
a per-referrer counter, assigned once per referral in one atomic update, so
two trigger passes can never both hold the 10th and a retry keeps its number. One call at a time works on a
receipt: it takes a short lease first, and any other call for the same
referral side gets the receipt as it stands.
"""
from datetime import datetime, timedelta, timezone
import hashlib
from uuid import uuid4
from typing import Any, Dict, Optional

from pymongo.errors import DuplicateKeyError

from core import finance_features
from core.entitlements import plan_by_code
from core.stripe_client import stripe_api_key, stripe_client, stripe_env_flag_enabled, stripe_key_mode

RECEIPTS = 'referral_credit_receipts'
COUNTERS = 'referral_credit_counters'
PROVIDER_REFERRER_MONTHS = 1   # founder P1b, 27 Oct 2026: the referrer earns 1 month, as for a barn
TERMS = {
    'version': 'B19-P1b-2026-10-27',
    'referrer_months': {'barn': 1, 'trainer': 2, 'provider': PROVIDER_REFERRER_MONTHS},
    'referee_months': 1,
    'milestone_ordinal': 10,
    'milestone_total_months': 12,
}
ROLES = frozenset({'referrer', 'referee'})
REFERRED_KINDS = frozenset({'barn', 'trainer', 'provider'})
MILESTONE_KINDS = frozenset({'barn', 'trainer'})   # the kinds that count toward the 10th-referral top-up
EXCLUDED_ROLES = frozenset({'veterinarian'})
# Longer than a Stripe call can run with the client's default timeout and
# retries, so a lease does not lapse mid-call.
LEASE_SECONDS = 600
CURRENT_STATUSES = ('active', 'trialing', 'past_due')
LIVE_FLAG = 'STRIPE_LIVE_REFERRAL_CREDIT_ENABLED'
TEST_KEY_MODES = frozenset({'restricted_test', 'secret_test'})

STATE_OFF = 'off'
STATE_GRANTED = 'granted'
STATE_STORE_OFFER_OWED = 'store_offer_owed'
HELD = ('held_no_billing_source', 'held_excluded_role', 'held_ordinal_mismatch', 'held_live_not_enabled',
        'held_no_plan_price', 'held_provider_error')
STATE_IN_FLIGHT = 'in_flight'
FINAL = (STATE_GRANTED, STATE_STORE_OFFER_OWED)


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _now() -> str:
    return _now_dt().isoformat()


def enabled(env=None) -> bool:
    return finance_features.enabled(finance_features.REFERRAL_CREDIT, env)


def receipt_id(referral_id: str, beneficiary_role: str) -> str:
    return f'{referral_id}:{beneficiary_role}'


def is_veterinarian(person: Optional[Dict[str, Any]]) -> bool:
    """Older accounts carry the role; current signups are service providers
    whose profile names the veterinarian type (core/signup_profile_types.py)."""
    person = person or {}
    profile = person.get('profile') or {}
    return ((person.get('role') or '').lower() in EXCLUDED_ROLES
            or 'veterinarian' in {(person.get('provider_type') or '').lower(), (profile.get('provider_type') or '').lower()}
            or 'veterinarian' in (person.get('profile_type') or profile.get('profile_type') or '').lower())


async def _billing_source(db, user_id: str) -> Optional[Dict[str, Any]]:
    """The subscription this person pays for now: web first, then store."""
    rows = await db.subscriptions.find({'owner_user_id': user_id, 'status': {'$in': list(CURRENT_STATUSES)}},
                                       {'_id': 0}).to_list(length=None)
    web = [r for r in rows if r.get('stripe_customer_id') and not str(r.get('id') or '').startswith('store_')]
    store = [r for r in rows if str(r.get('id') or '').startswith('store_')]
    return (web or store or [None])[0]


async def _lease(db, rid: str, base: Dict[str, Any]) -> Optional[str]:
    """Own this receipt for one pass, or None when it is final or another
    call holds it. The receipt is created on first contact."""
    try:
        await db[RECEIPTS].insert_one({'_id': rid, **base, 'state': STATE_IN_FLIGHT, 'created_at': _now()})
    except DuplicateKeyError:
        pass
    token = uuid4().hex
    now = _now_dt()
    taken = await db[RECEIPTS].find_one_and_update(
        {'_id': rid, 'state': {'$nin': list(FINAL)},
         '$or': [{'lease_until': {'$exists': False}}, {'lease_until': None}, {'lease_until': {'$lte': now.isoformat()}}]},
        {'$set': {'lease_token': token, 'lease_until': (now + timedelta(seconds=LEASE_SECONDS)).isoformat()}})
    return token if taken else None


async def _settle(db, rid: str, token: str, state: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    """Write this pass's outcome and release the lease."""
    await db[RECEIPTS].update_one({'_id': rid, 'lease_token': token},
                                  {'$set': {**fields, 'state': state, 'updated_at': _now(), 'lease_until': None,
                                            'lease_token': None}})
    return await db[RECEIPTS].find_one({'_id': rid}, {'_id': 0, 'lease_token': 0})


def _counter_key(rid: str) -> str:
    """A field-safe key that never merges two referral ids."""
    return hashlib.sha256(rid.encode()).hexdigest()


async def _claim_ordinal(db, referrer_id: str, rid: str, normal_months: int) -> Dict[str, Any]:
    """This referral's ordinal and normal months, assigned once in the
    referrer's counter (one atomic update keyed by referral), so a retry gets
    the same ordinal and no value is ever lost. Returns the counter row."""
    key = _counter_key(rid)
    for _ in range(2):
        try:
            await db[COUNTERS].update_one(
                {'_id': referrer_id, f'by_referral.{key}': {'$exists': False}},
                [{'$set': {'claimed': {'$add': [{'$ifNull': ['$claimed', 0]}, 1]}}},
                 {'$set': {f'by_referral.{key}': {'ordinal': '$claimed', 'normal_months': normal_months}}}],
                upsert=True)
        except DuplicateKeyError:
            pass  # the row exists: either this referral is already assigned, or a first claim raced
        counter = await db[COUNTERS].find_one({'_id': referrer_id})
        if key in ((counter or {}).get('by_referral') or {}):
            return counter
    raise RuntimeError('referral ordinal could not be assigned')


def _earned_before(counter: Dict[str, Any], ordinal: int) -> int:
    return sum(int(v.get('normal_months') or 0) for v in (counter.get('by_referral') or {}).values()
               if int(v.get('ordinal') or 0) < ordinal)


def _client():
    return stripe_client()


def _as_dict(obj) -> Dict[str, Any]:
    return obj if isinstance(obj, dict) else (obj.to_dict() if hasattr(obj, 'to_dict') else dict(obj))


def _stripe_credit(customer_id: str, amount_cents: int, currency: str, rid: str, months: int) -> Dict[str, Any]:
    txn = _client().v1.customers.balance_transactions.create(
        customer_id,
        params={'amount': -abs(int(amount_cents)), 'currency': currency or 'usd',
                'description': f'EquineSync referral credit: {months} month(s)',
                'metadata': {'equinesync_referral_receipt': rid, 'equinesync_referral_terms': TERMS['version']}},
        options={'idempotency_key': f'referral-credit:{rid}'})
    return _as_dict(txn)


def _existing_credit(customer_id: str, rid: str) -> Optional[Dict[str, Any]]:
    """A credit already made for this receipt (an earlier attempt whose
    answer was lost); Stripe keeps idempotency keys only about a day."""
    page = _as_dict(_client().v1.customers.balance_transactions.list(customer_id, params={'limit': 100}))
    for txn in page.get('data') or []:
        txn = _as_dict(txn)
        if (txn.get('metadata') or {}).get('equinesync_referral_receipt') == rid:
            return txn
    return None


async def grant(db, *, referral_id: str, beneficiary_user_id: str, beneficiary_role: str, referred_kind: str,
                reason_ref: Optional[str] = None, expected_ordinal: Optional[int] = None) -> Dict[str, Any]:
    """Pay one side of one referral, once. Returns the receipt (``state`` says
    granted, store_offer_owed, off, in_flight, or which hold applies)."""
    if beneficiary_role not in ROLES or referred_kind not in REFERRED_KINDS:
        raise ValueError('beneficiary_role must be referrer or referee; referred_kind barn, trainer or provider')
    if not enabled():
        return {'state': STATE_OFF}
    rid = receipt_id(referral_id, beneficiary_role)
    base = {'referral_id': referral_id, 'beneficiary_user_id': beneficiary_user_id, 'beneficiary_role': beneficiary_role,
            'referred_kind': referred_kind, 'reason_ref': reason_ref, 'terms_version': TERMS['version']}
    token = await _lease(db, rid, base)
    if not token:  # final already, or another pass is working on it
        return await db[RECEIPTS].find_one({'_id': rid}, {'_id': 0, 'lease_token': 0})
    try:
        return await _grant_leased(db, rid, token, base, expected_ordinal)
    except Exception as exc:
        await _settle(db, rid, token, 'held_provider_error', {'error_class': type(exc).__name__})
        raise


async def _grant_leased(db, rid, token, base, expected_ordinal):
    person = await db.users.find_one({'id': base['beneficiary_user_id']}, {'_id': 0})
    if is_veterinarian(person):
        return await _settle(db, rid, token, 'held_excluded_role', base)
    source = await _billing_source(db, base['beneficiary_user_id'])
    if not source:
        return await _settle(db, rid, token, 'held_no_billing_source', base)

    referrer = base['beneficiary_role'] == 'referrer'
    normal = TERMS['referrer_months'][base['referred_kind']] if referrer else TERMS['referee_months']
    months, ordinal, milestone = normal, None, None
    if referrer and base['referred_kind'] in MILESTONE_KINDS:
        counter = await _claim_ordinal(db, base['beneficiary_user_id'], rid, normal)
        ordinal = int(counter['by_referral'][_counter_key(rid)]['ordinal'])
        if expected_ordinal is not None and expected_ordinal != ordinal:
            return await _settle(db, rid, token, 'held_ordinal_mismatch',
                                 {**base, 'ordinal': ordinal, 'expected_ordinal': expected_ordinal})
        if ordinal == TERMS['milestone_ordinal']:
            months = max(normal, TERMS['milestone_total_months'] - _earned_before(counter, ordinal))
            milestone = TERMS['milestone_ordinal']
    claim = {**base, 'months': months, 'ordinal': ordinal, 'milestone': milestone, 'subscription_id': source.get('id')}

    if str(source.get('id') or '').startswith('store_'):
        return await _settle(db, rid, token, STATE_STORE_OFFER_OWED, {**claim, 'source': 'store'})
    try:
        monthly = int(plan_by_code(source.get('plan_tier_code')).get('monthly_price_cents') or 0)
    except ValueError:
        monthly = 0
    if monthly <= 0:
        return await _settle(db, rid, token, 'held_no_plan_price', {**claim, 'source': 'stripe'})
    # Any key that is not a test key needs its own live switch (fail closed).
    if stripe_key_mode(stripe_api_key()) not in TEST_KEY_MODES and not stripe_env_flag_enabled(LIVE_FLAG):
        return await _settle(db, rid, token, 'held_live_not_enabled', {**claim, 'source': 'stripe'})

    current = await db[RECEIPTS].find_one({'_id': rid}, {'_id': 0})
    # The first attempt fixes the amount; a retry never changes what is asked.
    amount = int(current.get('attempt_amount_cents') or months * monthly)
    await db[RECEIPTS].update_one({'_id': rid, 'lease_token': token},
                                  {'$set': {**claim, 'attempt_amount_cents': amount, 'monthly_price_cents': monthly}})
    txn = None
    if current.get('attempt_amount_cents'):  # an earlier attempt may have landed, whatever its recorded state
        txn = _existing_credit(source['stripe_customer_id'], rid)
    if txn is None:
        if not await db[RECEIPTS].find_one({'_id': rid, 'lease_token': token}, {'_id': 1}):
            return await db[RECEIPTS].find_one({'_id': rid}, {'_id': 0, 'lease_token': 0})  # lease lost; leave it to its holder
        try:
            txn = _stripe_credit(source['stripe_customer_id'], amount, source.get('currency') or 'usd', rid, months)
        except Exception as exc:  # retried on the trigger's next pass
            return await _settle(db, rid, token, 'held_provider_error', {**claim, 'source': 'stripe',
                                                                          'error_class': type(exc).__name__})
    return await _settle(db, rid, token, STATE_GRANTED, {**claim, 'source': 'stripe', 'amount_cents': amount,
                                                         'stripe_customer_balance_transaction_id': txn.get('id'),
                                                         'granted_at': _now()})
