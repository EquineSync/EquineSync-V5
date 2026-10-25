"""FIN02-RP1: finite synthetic probes of the real refund route and claim helper.

Run only after explicit finite execution admission, using unittest discovery to
avoid pytest's application conftest. No server/TestClient/lifespan, SDK client,
real DB, PC05 fixture or external network is used. These probes do not prove
provider behavior, editor replay, fee settlement, or broader family acceptance.
"""
import copy
from contextlib import ExitStack
from datetime import datetime, timezone
import importlib
import importlib.abc
import os
from pathlib import Path
import socket
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


_MISSING = object()
_NOW = datetime(2026, 10, 22, 9, 0, tzinfo=timezone.utc)


def _deny(*args, **kwargs):
    raise AssertionError('RP1 forbids network, real clients and app lifecycle')


class _NoDatabase:
    def __getattr__(self, name):
        return _deny()


class _NoRuntimeImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if (fullname.split('.')[0] in {'server', 'motor', 'uvicorn'}
                or fullname == 'core.lifespan'
                or fullname.rsplit('.', 1)[-1] in {'conftest', 'test_pc05_real_transactions'}):
            _deny()
        return None


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _NOW if tz else _NOW.replace(tzinfo=None)


def _value(row, key):
    for part in key.split('.'):
        if not isinstance(row, dict) or part not in row:
            return _MISSING
        row = row[part]
    return row


def _matches(row, query):
    for key, expected in query.items():
        actual = _value(row, key)
        if isinstance(expected, dict) and set(expected) == {'$exists'}:
            if (actual is not _MISSING) != expected['$exists']:
                return False
        elif actual != expected:
            return False
    return True


class _Collection:
    """Exact synthetic CAS, including both sides of an acknowledgement loss."""
    def __init__(self, rows=()):
        self.rows = copy.deepcopy(list(rows))
        self.failures = {}
        self.events = []
        self.late_writes = []

    async def find_one(self, query, projection=None):
        row = next((row for row in self.rows if _matches(row, query)), None)
        return copy.deepcopy(row)

    async def insert_one(self, row):
        self.rows.append(copy.deepcopy(row))

    def _apply(self, row, update):
        for key, value in update.get('$set', {}).items():
            row[key] = copy.deepcopy(value)
        for key, value in update.get('$push', {}).items():
            row.setdefault(key, []).append(copy.deepcopy(value))

    async def update_one(self, query, update):
        row = next((row for row in self.rows if _matches(row, query)), None)
        effect = update.get('$set', {}).get('financial_effect', _MISSING)
        phase = ('complete' if effect is None else
                 next(reversed(effect['observations'])) if effect.get('observations') else 'claim')
        self.events.append(phase)
        mode = self.failures.pop(phase, None)
        if mode == 'before':
            raise TimeoutError('synthetic pre-write acknowledgement loss')
        if mode == 'cas' or row is None:
            return SimpleNamespace(acknowledged=True, matched_count=0)
        if mode == 'late':
            self.late_writes.append((copy.deepcopy(query), copy.deepcopy(update)))
            raise TimeoutError('synthetic delayed write')
        self._apply(row, update)
        if mode == 'after':
            raise TimeoutError('synthetic saved write, lost acknowledgement')
        return SimpleNamespace(acknowledged=mode != 'unack', matched_count=1)

    def land_late_writes(self):
        for query, update in self.late_writes:
            row = next((row for row in self.rows if _matches(row, query)), None)
            if row is not None:
                self._apply(row, update)
        self.late_writes.clear()


class _Receipt:
    def __init__(self, value):
        self.value = value

    def to_dict(self):
        return copy.deepcopy(self.value)


class _Provider:
    def __init__(self, purchases):
        self.purchases = purchases
        self.calls = []
        self.responses = {}
        self.v1 = SimpleNamespace(
            refunds=SimpleNamespace(create=self.refund),
            payment_intents=SimpleNamespace(retrieve=self.lookup),
            transfers=SimpleNamespace(reversals=SimpleNamespace(create=self.reversal)),
        )

    def _result(self, name, default, **call):
        self.calls.append({'kind': name, **copy.deepcopy(call),
                           'effect_at_call': copy.deepcopy(self.purchases.rows[0].get('financial_effect'))})
        value = self.responses.get(name, default)
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)

    def refund(self, *, params, options):
        return self._result('refund', _Receipt({
            'id': 're_synthetic', 'status': 'succeeded', 'amount': params['amount'],
            'currency': 'usd', 'payment_intent': params['payment_intent'],
        }), params=params, options=options)

    def lookup(self, intent_id, *, params):
        return self._result('lookup', {'id': intent_id, 'latest_charge': {'transfer': 'tr_synthetic'}},
                            intent_id=intent_id, params=params)

    def reversal(self, transfer_id, *, params, options):
        return self._result('reversal', _Receipt({
            'id': 'trr_synthetic', 'amount': params['amount'], 'currency': 'usd', 'transfer': transfer_id,
        }), transfer_id=transfer_id, params=params, options=options)


class RefundReceiptTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # All fences precede any production import. Keep a private module graph
        # and restore it so the ordinary suite is not contaminated by our fakes.
        cls.fences = ExitStack()
        cls.addClassCleanup(cls.fences.close)
        for name in ('connect', 'connect_ex', 'sendto'):
            cls.fences.enter_context(patch.object(socket.socket, name, _deny))
        for name in ('create_connection', 'getaddrinfo'):
            cls.fences.enter_context(patch.object(socket, name, _deny))
        finder = _NoRuntimeImports()
        sys.meta_path.insert(0, finder)
        cls.fences.callback(sys.meta_path.remove, finder)
        names = lambda key: key.split('.')[0] in {'core', 'routes', 'stripe', 'pymongo'}
        saved = {key: value for key, value in sys.modules.copy().items() if names(key)}
        for key in saved:
            del sys.modules[key]

        def restore_modules():
            for key in list(sys.modules):
                if names(key):
                    del sys.modules[key]
            sys.modules.update(saved)

        cls.fences.callback(restore_modules)
        backend = Path(__file__).resolve().parents[1]
        for name in ('core', 'routes'):
            module = ModuleType(name)
            module.__path__ = [str(backend / name)]
            sys.modules[name] = module
        no_db = ModuleType('core.db')
        no_db.db = _NoDatabase()
        sys.modules['core.db'] = no_db
        stripe = ModuleType('stripe')
        stripe.StripeClient = _deny
        stripe.StripeError = type('SyntheticStripeError', (Exception,), {})
        sys.modules['stripe'] = stripe
        pymongo = ModuleType('pymongo')
        pymongo.__path__ = []
        pymongo.MongoClient = _deny
        pymongo.AsyncMongoClient = _deny
        errors = ModuleType('pymongo.errors')
        errors.DuplicateKeyError = type('SyntheticDuplicateKeyError', (Exception,), {})
        pymongo.errors = errors
        sys.modules['pymongo'] = pymongo
        sys.modules['pymongo.errors'] = errors
        cls.route = importlib.import_module('routes.trainer_billing_packages')
        cls.effects = importlib.import_module('core.financial_effect_claims')
        cls.editor = importlib.import_module('core.finance_editor_commands')
        cls.HTTPException = importlib.import_module('fastapi').HTTPException
        cls.fences.enter_context(patch.object(cls.effects, 'datetime', _FrozenDatetime))
        cls.fences.enter_context(patch.object(cls.route, '_now', lambda: _NOW))
        cls.fences.enter_context(patch.dict(os.environ, {
            'STRIPE_API_KEY': 'sk_test_fin02_synthetic', 'ENVIRONMENT': 'test',
        }, clear=True))

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.user = {'id': 'trainer_synthetic', 'role': 'trainer', 'minor_status': 'adult'}
        self.request = SimpleNamespace(state=SimpleNamespace(editor_request_id='rp1_synthetic_request'))
        self.audit = AsyncMock()
        self.stack.enter_context(patch.object(self.route.audit, 'record', self.audit))
        self.new_scenario()

    def new_scenario(self, *, remaining=7):
        self.original = {
            'id': 'purchase_synthetic', 'trainer_user_id': self.user['id'],
            'purchased_by_user_id': 'payer_synthetic', 'status': 'active',
            'stripe_payment_intent_id': 'pi_synthetic', 'lesson_credits_total': 10,
            'lesson_credits_remaining': remaining, 'trainer_proceeds_cents': 15000,
            'platform_service_fee_cents': 1050, 'amount_cents': 16050,
            'refunded_credits': 0, 'refunded_amount_cents': 0, 'refunds': [],
        }
        self.purchases = _Collection([self.original])
        self.db = SimpleNamespace(trainer_package_purchases=self.purchases, notifications=_Collection())
        self.provider = _Provider(self.purchases)
        self.stack.enter_context(patch.object(self.route, 'stripe_client', lambda key: self.provider))

        async def current_user():
            return self.user

        router = self.route.build_router(db=self.db, get_current_user=current_user)
        self.endpoint = next(r.endpoint for r in router.routes
                             if r.path == '/trainer/package-purchases/{purchase_id}/refund' and 'POST' in r.methods)
        self.audit.reset_mock()

    async def call(self, *, credits=None, user=None):
        body = self.route.PurchaseRefundIn(lesson_credits=credits, reason='Synthetic request')
        return await self.endpoint(self.original['id'], body, self.request,
                                   user=self.user if user is None else user)

    def kinds(self):
        return [call['kind'] for call in self.provider.calls]

    def held(self):
        row = self.purchases.rows[0]
        self.assertEqual(row['financial_effect']['state'], 'pending')
        self.assertEqual(row['lesson_credits_remaining'], self.original['lesson_credits_remaining'])
        self.assertEqual(row['refunded_amount_cents'], 0)
        self.assertEqual(row['refunds'], [])
        self.assertFalse(row.get('financial_effects'))
        self.assertEqual(self.db.notifications.rows, [])
        self.audit.assert_not_awaited()
        return row['financial_effect']['observations']

    def good_refund(self):
        return {'id': 're_synthetic', 'status': 'succeeded', 'amount': 10500,
                'currency': 'usd', 'payment_intent': 'pi_synthetic'}

    def good_reversal(self):
        return {'id': 'trr_synthetic', 'amount': 10500, 'currency': 'usd', 'transfer': 'tr_synthetic'}

    async def test_RP01_intent_is_saved_before_refund_dispatch(self):
        await self.call()
        call = self.provider.calls[0]
        effect = call['effect_at_call']
        intent = effect['observations']['intent']
        self.assertEqual(self.purchases.events[:2], ['claim', 'intent'])
        self.assertEqual(intent['purchase_id'], self.original['id'])
        self.assertEqual(intent['actor_id'], self.user['id'])
        self.assertEqual(intent['request_id'], 'rp1_synthetic_request')
        self.assertEqual((intent['payment_intent'], intent['currency'], intent['refund_cents']),
                         ('pi_synthetic', 'usd', 10500))
        for call in (self.provider.calls[0], self.provider.calls[2]):
            self.assertEqual(call['params']['metadata']['equinesync_operation_id'], effect['id'])
        self.assertEqual(self.provider.calls[0]['options']['idempotency_key'], 'package-refund:' + effect['id'])
        self.assertEqual(self.provider.calls[2]['options']['idempotency_key'], 'package-refund-reversal:' + effect['id'])

    async def test_RP02_intent_save_failure_dispatches_nothing(self):
        for mode in ('before', 'after', 'unack', 'cas', 'late'):
            with self.subTest(mode=mode):
                self.new_scenario()
                self.purchases.failures['intent'] = mode
                with self.assertRaises((TimeoutError, self.HTTPException)):
                    await self.call()
                self.assertEqual(self.kinds(), [])
                self.assertEqual(self.purchases.rows[0]['financial_effect']['state'], 'pending')
                self.assertEqual(self.purchases.rows[0]['lesson_credits_remaining'], 7)
                self.assertFalse(self.purchases.rows[0].get('financial_effects'))

    async def test_RP03_exact_full_unused_receipt_preserves_option_c(self):
        self.new_scenario(remaining=10)
        result = await self.call()
        self.assertEqual(self.kinds(), ['refund'])
        params = self.provider.calls[0]['params']
        self.assertEqual(params['amount'], 16050)
        self.assertIs(params['reverse_transfer'], True)
        self.assertIs(params['refund_application_fee'], True)
        self.assertEqual(result['refund']['fee_refunded_cents'], 1050)
        self.assertEqual(result['refund']['fee_retained_cents'], 0)
        self.assertEqual(result['purchase']['lesson_credits_remaining'], 0)
        observations = result['purchase']['financial_effects'][0]['observations']
        self.assertEqual(set(observations), {'intent', 'refund'})
        self.assertEqual(observations['refund']['validation'], 'confirmed')
        self.assertNotIn('fee_receipt', observations)

    async def test_RP04_pending_refund_saves_reference_and_stops(self):
        for status in ('pending', 'requires_action'):
            with self.subTest(status=status):
                self.new_scenario()
                self.provider.responses['refund'] = {**self.good_refund(), 'status': status}
                with self.assertRaises(self.HTTPException) as caught:
                    await self.call()
                self.assertEqual(caught.exception.status_code, 409)
                self.assertEqual(self.kinds(), ['refund'])
                observed = self.held()['refund']
                self.assertEqual(observed['id'], 're_synthetic')
                self.assertEqual(observed['status'], status)
                self.assertEqual(observed['validation'], 'unconfirmed')

    async def test_RP05_invalid_refund_receipts_never_complete(self):
        cases = []
        for key in ('id', 'status', 'amount', 'currency', 'payment_intent'):
            receipt = self.good_refund()
            del receipt[key]
            cases.append(('missing_' + key, receipt))
        for key, value in (('amount', 1), ('amount', True), ('amount', '10500'), ('amount', 10500.0),
                           ('currency', 'eur'), ('payment_intent', 'pi_other'), ('status', 'made_up'),
                           ('id', 'secret text'), ('id', ''), ('id', 'pi_wrong_kind'), ('id', 're_'), ('status', [])):
            cases.append((key + repr(value), {**self.good_refund(), key: value}))
        cases += [('none', None), ('list', []), ('bad_object', _Receipt('invalid'))]
        for name, receipt in cases:
            with self.subTest(case=name):
                self.new_scenario()
                self.provider.responses['refund'] = receipt
                with self.assertRaises(self.HTTPException):
                    await self.call()
                self.assertEqual(self.kinds(), ['refund'])
                self.assertEqual(self.held()['refund']['validation'], 'unconfirmed')

    async def test_RP06_terminal_failure_is_not_unknown_or_success(self):
        for status in ('failed', 'canceled', 'unknown'):
            with self.subTest(status=status):
                self.new_scenario()
                self.provider.responses['refund'] = {**self.good_refund(), 'status': status}
                with self.assertRaises(self.HTTPException):
                    await self.call()
                self.assertEqual(self.held()['refund']['status'], status)
                self.assertEqual(self.kinds(), ['refund'])
        self.new_scenario()
        self.provider.responses['refund'] = TimeoutError('synthetic unknown response')
        with self.assertRaises(TimeoutError):
            await self.call()
        self.assertEqual(set(self.held()), {'intent'})  # No receipt is not failed.
        with self.assertRaises(self.HTTPException):
            await self.call()
        self.assertEqual(self.kinds(), ['refund'])

    async def test_RP07_refund_reference_survives_lookup_or_reversal_failure(self):
        for phase in ('lookup', 'reversal'):
            with self.subTest(phase=phase):
                self.new_scenario()
                self.provider.responses[phase] = TimeoutError('synthetic later-phase timeout')
                with self.assertRaises(TimeoutError):
                    await self.call()
                self.assertEqual(self.held()['refund']['validation'], 'confirmed')
                self.assertEqual(self.held()['refund']['id'], 're_synthetic')
                with self.assertRaises(self.HTTPException):
                    await self.call()
                self.assertEqual(self.kinds().count('refund'), 1)

    async def test_RP08_wrong_intent_or_transfer_blocks_reversal(self):
        cases = [None, {}, {'id': 'pi_other', 'latest_charge': {'transfer': 'tr_synthetic'}},
                 {'id': 'pi_synthetic', 'latest_charge': {}},
                 {'id': 'pi_synthetic', 'latest_charge': {'transfer': []}},
                 {'id': 'pi_synthetic', 'latest_charge': {'transfer': 'pi_wrong_kind'}},
                 {'id': 'pi_synthetic', 'latest_charge': {'transfer': 'not a reference'}},
                 {'id': 'pi_synthetic', 'latest_charge': 'ch_unexpanded'}]
        for value in cases:
            with self.subTest(value=value):
                self.new_scenario()
                self.provider.responses['lookup'] = value
                with self.assertRaises(self.HTTPException):
                    await self.call()
                self.assertEqual(self.kinds(), ['refund', 'lookup'])
                self.assertEqual(self.held()['refund']['validation'], 'confirmed')
        # Failure to durably pin the second phase must also stop its dispatch.
        for mode in ('before', 'after', 'unack', 'cas'):
            self.new_scenario()
            self.purchases.failures['reversal_intent'] = mode
            with self.assertRaises((TimeoutError, self.HTTPException)):
                await self.call()
            self.assertEqual(self.kinds(), ['refund', 'lookup'])
            self.assertEqual(self.held()['refund']['validation'], 'confirmed')

    async def test_RP09_refund_observation_save_failure_stops_next_effect(self):
        for mode in ('before', 'after', 'unack', 'cas', 'late'):
            with self.subTest(mode=mode):
                self.new_scenario()
                self.purchases.failures['refund'] = mode
                with self.assertRaises((TimeoutError, self.HTTPException)):
                    await self.call()
                self.assertEqual(self.kinds(), ['refund'])
                self.held()
                self.purchases.land_late_writes()
                with self.assertRaises(self.HTTPException):
                    await self.call()
                self.assertEqual(self.kinds(), ['refund'])
                self.held()

    async def test_RP10_exact_partial_reversal_is_saved_before_completion(self):
        result = await self.call()
        self.assertEqual(self.kinds(), ['refund', 'lookup', 'reversal'])
        self.assertEqual(self.purchases.events, ['claim', 'intent', 'refund', 'reversal_intent', 'reversal', 'complete'])
        lookup_effect = self.provider.calls[1]['effect_at_call']
        self.assertEqual(lookup_effect['observations']['refund']['validation'], 'confirmed')
        reversal_effect = self.provider.calls[2]['effect_at_call']
        self.assertEqual(reversal_effect['observations']['reversal_intent'], {
            'payment_intent': 'pi_synthetic', 'transfer': 'tr_synthetic', 'amount': 10500, 'currency': 'usd'})
        self.assertEqual(self.provider.calls[2]['params']['amount'], 10500)
        row = result['purchase']
        self.assertEqual((row['lesson_credits_remaining'], row['refunded_amount_cents']), (0, 10500))
        self.assertEqual((result['refund']['fee_retained_cents'], result['refund']['fee_refunded_cents']), (1050, 0))
        proof = row['financial_effects'][0]
        self.assertEqual(proof['observations']['refund']['id'], 're_synthetic')
        self.assertEqual(proof['observations']['reversal']['id'], 'trr_synthetic')
        self.assertEqual(proof['observations']['reversal']['validation'], 'confirmed')
        self.assertNotIn('status', proof['observations']['reversal'])
        self.assertIsNone(row['financial_effect'])
        self.assertEqual(len(self.db.notifications.rows), 1)
        self.audit.assert_awaited_once()

    async def test_RP11_mismatched_reversal_keeps_confirmed_refund(self):
        cases = []
        for key in ('id', 'amount', 'currency', 'transfer'):
            value = self.good_reversal()
            del value[key]
            cases.append(value)
        cases += [{**self.good_reversal(), key: value} for key, value in (
            ('id', []), ('id', 're_wrong_kind'), ('id', 'trr_'), ('amount', True), ('amount', 10500.0), ('amount', 1),
            ('currency', 'eur'), ('transfer', 'tr_other'))]
        for value in cases:
            with self.subTest(receipt=value):
                self.new_scenario()
                self.provider.responses['reversal'] = value
                with self.assertRaises(self.HTTPException):
                    await self.call()
                observations = self.held()
                self.assertEqual(observations['refund']['validation'], 'confirmed')
                self.assertEqual(observations['reversal']['validation'], 'unconfirmed')
                self.assertEqual(observations['reversal']['id'], value.get('id') if isinstance(value.get('id'), str) else None)
        for mode in ('before', 'after', 'unack', 'cas', 'late'):
            self.new_scenario()
            self.purchases.failures['reversal'] = mode
            with self.assertRaises((TimeoutError, self.HTTPException)):
                await self.call()
            self.assertEqual(self.held()['refund']['validation'], 'confirmed')
            self.assertEqual(self.kinds().count('reversal'), 1)

    async def test_RP12_completion_loss_preserves_history_or_hold(self):
        for mode in ('before', 'after', 'unack'):
            with self.subTest(mode=mode):
                self.new_scenario()
                self.purchases.failures['complete'] = mode
                with self.assertRaises((TimeoutError, self.HTTPException)):
                    await self.call()
                row = self.purchases.rows[0]
                if mode == 'before':
                    self.assertEqual(self.held()['reversal']['validation'], 'confirmed')
                    with self.assertRaises(self.HTTPException):
                        await self.call()
                else:
                    self.assertIsNone(row['financial_effect'])
                    self.assertEqual(len(row['financial_effects']), 1)
                    self.assertEqual(row['financial_effects'][0]['observations']['refund']['id'], 're_synthetic')
                    self.assertEqual(row['financial_effects'][0]['observations']['reversal']['id'], 'trr_synthetic')
                    self.assertEqual(row['refunded_amount_cents'], 10500)
                    # Do not retry after saved completion. Direct-call replay
                    # without stable editor identity is outside RP1's proof.
                self.assertEqual(self.kinds().count('refund'), 1)
                self.assertEqual(self.kinds().count('reversal'), 1)

    async def test_RP13_concurrent_or_repeated_request_keeps_one_claim(self):
        import asyncio
        first, second = await asyncio.gather(*(
            self.effects.claim(self.purchases, copy.deepcopy(self.original), user=self.user,
                               kind='refund', request_id=str(n)) for n in range(2)
        ), return_exceptions=True)
        self.assertIsInstance(first, dict)
        self.assertIsInstance(second, self.HTTPException)
        self.assertEqual(self.kinds(), [])
        effect = await self.effects.observe(self.purchases, self.original, first, phase='intent', observation={'amount': 10500})
        same = await self.effects.observe(self.purchases, self.original, effect, phase='intent', observation={'amount': 10500})
        self.assertEqual(same, effect)
        for stale in (first, {**effect, 'id': 'different_effect'}, {**effect, 'actor_id': 'other_actor'}):
            with self.assertRaises(self.HTTPException):
                await self.effects.observe(self.purchases, self.original, stale, phase='refund', observation={'id': 're_other'})
        with self.assertRaises(self.HTTPException):
            await self.effects.observe(self.purchases, self.original, effect, phase='intent', observation={'amount': 1})
        later = await self.effects.observe(self.purchases, self.original, effect, phase='reversal_intent', observation={'transfer': 'tr_synthetic'})
        with self.assertRaises(self.HTTPException):
            await self.effects.observe(self.purchases, self.original, later, phase='reversal_intent', observation={'transfer': 'tr_other'})
        with self.assertRaises(self.HTTPException):
            await self.effects.complete(self.purchases, self.original, effect, {'status': 'refunded'})
        self.assertEqual(self.purchases.rows[0]['financial_effect'], later)
        # Existing reviewed-source context guard still applies to this route.
        self.new_scenario()
        token = self.editor.EXPECTED_SOURCE.set({'trainer_package_purchases': [{**self.original, 'amount_cents': 1}]})
        try:
            with self.assertRaises(self.HTTPException):
                await self.call()
        finally:
            self.editor.EXPECTED_SOURCE.reset(token)
        self.assertEqual(self.kinds(), [])

    async def test_RP14_other_actor_minor_and_nontrainer_are_denied(self):
        for user in ({**self.user, 'id': 'other_trainer'}, {**self.user, 'role': 'horse_owner'},
                     {**self.user, 'minor_status': 'minor_13_to_17'}):
            with self.subTest(user=user):
                self.new_scenario()
                with self.assertRaises(self.HTTPException):
                    await self.call(user=user)
                self.assertEqual(self.kinds(), [])
                self.assertEqual(self.purchases.rows[0], self.original)
        # Existing live gate must remain fail-closed even with a fake provider.
        self.new_scenario()
        with patch.dict(os.environ, {'STRIPE_API_KEY': 'sk_live_synthetic_not_a_credential'}):
            with self.assertRaises(self.HTTPException) as caught:
                await self.call()
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(self.kinds(), [])
        self.assertEqual(self.purchases.rows[0], self.original)

    async def test_RP15_existing_provider_claim_complete_contract_is_unchanged(self):
        row = {'id': 'provider_invoice_synthetic', 'provider_user_id': 'provider_synthetic', 'status': 'open', 'total': 10}
        collection = _Collection([row])
        effect = await self.effects.claim(collection, row, user={'id': 'provider_synthetic'}, kind='checkout', request_id='provider_request')
        self.assertEqual(effect['kind'], 'checkout')
        self.assertNotIn('observations', effect)
        proof = await self.effects.complete(collection, row, effect, {'stripe_checkout_session_id': 'cs_synthetic'}, provider_id='cs_synthetic')
        self.assertEqual(proof['state'], 'completed')
        self.assertEqual(proof['provider_id'], 'cs_synthetic')
        self.assertEqual(collection.rows[0]['stripe_checkout_session_id'], 'cs_synthetic')
        self.assertEqual(collection.rows[0]['financial_effects'], [proof])
        self.assertIsNone(collection.rows[0]['financial_effect'])

    async def test_RP16_observations_are_safe_and_do_not_invent_policy(self):
        self.provider.responses['refund'] = {**self.good_refund(), 'metadata': {'secret': 'DO_NOT_STORE'},
                                             'client_secret': 'DO_NOT_STORE', 'failure_reason': 'private text'}
        self.provider.responses['reversal'] = {**self.good_reversal(), 'metadata': {'secret': 'DO_NOT_STORE'}}
        result = await self.call()
        observations = result['purchase']['financial_effects'][0]['observations']
        self.assertEqual(set(observations['refund']), {'id', 'amount', 'currency', 'payment_intent', 'status', 'validation', 'issues'})
        self.assertEqual(set(observations['reversal']), {'id', 'amount', 'currency', 'transfer', 'validation', 'issues'})
        self.assertNotIn('DO_NOT_STORE', repr(observations))
        self.assertFalse(any('policy' in key or 'approval' in key or 'guardian' in key for key in observations['intent']))
        for remaining, credits, expected in ((10, 10, 16050), (7, 7, 10500), (8, 2, 3000), (6, 6, 9000)):
            row = {**self.original, 'lesson_credits_remaining': remaining}
            self.assertEqual(self.route.refund_plan(row, credits)['refund_cents'], expected)


if __name__ == '__main__':
    unittest.main()
