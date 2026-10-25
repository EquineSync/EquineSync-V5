"""FF-38-R004: AI invoice preparations stay recoverable while generation is off.

Offline fake storage (the bridge harness), not Mongo/normal-login acceptance.
"""
from copy import deepcopy
import unittest
from unittest.mock import patch

from fastapi import HTTPException
import httpx
from fastapi import FastAPI

from core import ai_invoice_drafts as a
from tests.test_ai_invoice_draft_bridge import BridgeTests

LANE_OFF_RECOVERY_ON = {'AI_BILLING_DRAFTS_ENABLED': 'false', 'AI_FEATURES': 'billing_recovery'}
LANE_OFF_RECOVERY_OFF = {'AI_BILLING_DRAFTS_ENABLED': 'false', 'AI_FEATURES': ''}


class RecoveryReadTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = BridgeTests.asyncSetUp
    asyncTearDown = BridgeTests.asyncTearDown
    prepared = BridgeTests.prepared
    reviewed = BridgeTests.reviewed
    confirmation = BridgeTests.confirmation
    generate = BridgeTests.generate
    owner = BridgeTests.owner

    def code(self, exc):
        return exc.detail.get('code') if isinstance(exc.detail, dict) else None

    async def held_unknown(self):
        """A confirm whose invoice owner call had an uncertain outcome."""
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        sent = []
        async def uncertain(body, request, user):
            sent.append(body)
            raise OSError('lost before the owner answered')
        self.bridge.create_invoice = uncertain
        result = await self.bridge.confirm(self.user, row['id'], self.confirmation(row), None)
        self.assertEqual(result['command']['outcomes'][0]['state'], 'outcome_unknown')
        self.bridge.create_invoice = self.owner
        return row, sent

    async def test_generation_off_keeps_reads_but_refuses_every_mutator(self):
        row, body = await self.prepared(); row, _ = await self.reviewed(row)
        before_generations = len(self.generations)
        with patch.dict('os.environ', LANE_OFF_RECOVERY_ON):
            listed = await self.bridge.list_owned(self.user, recovery=True)
            self.assertEqual([p['id'] for p in listed['preparations']], [row['id']])
            read = await self.bridge.read(self.user, row['id'], recovery=True)
            self.assertEqual(read['preparation']['units'][0]['state'], 'reviewed')
            receipt = await self.bridge.command(self.user, row['id'], 'review_request_one', recovery=True)
            self.assertEqual(receipt['command']['state'], 'completed')
            # Mutators keep the activation-required default.
            for attempt in (
                lambda: self.bridge.prepare(self.user, a.Prepare(**{**body.model_dump(), 'request_id': 'prepare_request_two'}), None),
                lambda: self.reviewed(read['preparation'], request_id='review_request_two'),
                lambda: self.bridge.confirm(self.user, row['id'], self.confirmation(read['preparation']), None),
                lambda: self.bridge.context(self.user, a.Scope(**self.scope)),
            ):
                with self.assertRaises(HTTPException) as denied:
                    await attempt()
                self.assertEqual(denied.exception.status_code, 403)
                self.assertEqual(self.code(denied.exception), 'ai_invoice_lane_unavailable')
        self.assertEqual(len(self.generations), before_generations)
        self.assertEqual(self.owner_calls, [])
        self.assertEqual(self.db.invoices.rows, [])

    async def test_unset_recovery_switch_is_a_full_suspension(self):
        row, _ = await self.prepared()
        with patch.dict('os.environ', LANE_OFF_RECOVERY_OFF):
            for attempt in (
                lambda: self.bridge.list_owned(self.user, recovery=True),
                lambda: self.bridge.read(self.user, row['id'], recovery=True),
                lambda: self.bridge.reconcile(self.user, row['id']),
            ):
                with self.assertRaises(HTTPException) as denied:
                    await attempt()
                self.assertEqual(denied.exception.status_code, 403)

    async def test_recovery_still_requires_current_adult_issuer_and_own_record(self):
        row, _ = await self.prepared()
        with patch.dict('os.environ', LANE_OFF_RECOVERY_ON):
            for change in ({'role': 'groom'}, {'minor_status': 'minor_13_to_17'}, {'disabled': True}):
                self.db.users.rows[0] = {**self.user, **change}
                with self.assertRaises(HTTPException):
                    await self.bridge.read(self.user, row['id'], recovery=True)
            self.db.users.rows[0] = deepcopy(self.user)
            other = {**self.user, 'id': 'other_manager'}
            self.db.users.rows.append(deepcopy(other))
            with self.assertRaises(HTTPException) as hidden:
                await self.bridge.read(other, row['id'], recovery=True)
            self.assertEqual(hidden.exception.status_code, 404)
            self.assertEqual((await self.bridge.list_owned(other, recovery=True))['preparations'], [])
            # A payer the issuer can no longer bill hides the preparation.
            self.db[a.PROPOSALS].rows[0]['scope']['owner_id'] = 'unavailable'
            self.assertEqual((await self.bridge.list_owned(self.user, recovery=True))['preparations'], [])

    async def test_receipt_check_adopts_owner_completion_and_holds_absent_receipt(self):
        row, sent = await self.held_unknown()
        with patch.dict('os.environ', LANE_OFF_RECOVERY_ON):
            # The owner has no receipt yet: absence is not proof of no effect.
            first = await self.bridge.reconcile(self.user, row['id'])
            self.assertEqual(first['checked_commands'][0]['outcomes'][0]['state'], 'outcome_unknown')
            self.assertEqual(first['preparation']['units'][0]['state'], 'outcome_unknown')
            # The owner's original request later turns out to have completed.
            await self.owner(sent[0], None, self.user)
            for _ in range(2):
                again = await self.bridge.reconcile(self.user, row['id'])
                unit = again['preparation']['units'][0]
                self.assertEqual(unit['state'], 'completed')
                self.assertEqual(unit['outcome']['invoice_number'], 'INV-0001')
            # Nothing left to check; no second invoice, no new owner call.
            self.assertEqual(again['checked_commands'], [])
        self.assertEqual(len(self.db.invoices.rows), 1)
        self.assertEqual(len(self.owner_calls), 1)
        self.assertEqual(len(self.db[a.CLAIMS].rows), 1)

    async def test_ready_retained_job_materializes_unreviewed_units_without_generation(self):
        async def slow(body, request, user, **kwargs):
            await self.generate(body, request, user, **kwargs)
            self.db.ai_draft_jobs.rows[-1]['status'] = 'running'
        self.bridge.create_job = slow
        row, _ = await self.prepared()
        self.assertEqual(row['units'], [])
        self.db.ai_draft_jobs.rows[-1]['status'] = 'draft_ready'
        with patch.dict('os.environ', LANE_OFF_RECOVERY_ON):
            read = await self.bridge.read(self.user, row['id'], recovery=True)
        self.assertEqual([u['state'] for u in read['preparation']['units']], ['unreviewed'])
        self.assertEqual(len(self.generations), 1)

    async def test_routes_report_recovery_separately_and_serve_receipt_check(self):
        from routes.ai_invoice_drafts import build_router
        row, sent = await self.held_unknown()
        await self.owner(sent[0], None, self.user)
        async def auth(): return self.user
        app = FastAPI(); app.include_router(build_router(db=self.db, get_current_user=auth, create_job=self.generate, create_invoice=self.owner))
        with patch.dict('os.environ', LANE_OFF_RECOVERY_ON):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                caps = (await client.get('/billing/ai-invoice-drafts/capabilities')).json()
                self.assertFalse(caps['available'])
                self.assertTrue(caps['recovery_available'])
                self.assertEqual(caps['manual_path'], '/billing')
                listed = await client.get('/billing/ai-invoice-drafts')
                self.assertEqual(listed.status_code, 200)
                checked = await client.get(f"/billing/ai-invoice-drafts/{row['id']}/receipt-check")
                self.assertEqual(checked.status_code, 200)
                self.assertEqual(checked.headers['cache-control'], 'no-store, private')
                self.assertEqual(checked.json()['preparation']['units'][0]['state'], 'completed')
                self.assertNotIn('generation_body', checked.text)
                self.assertNotIn('private veterinary', checked.text)
                confirm = await client.post(f"/billing/ai-invoice-drafts/{row['id']}/confirm",
                                            json=self.confirmation(row, request_id='confirm_request_two').model_dump())
                self.assertEqual(confirm.status_code, 403)
        with patch.dict('os.environ', LANE_OFF_RECOVERY_OFF):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                caps = (await client.get('/billing/ai-invoice-drafts/capabilities')).json()
                self.assertFalse(caps['recovery_available'])
                self.assertEqual((await client.get('/billing/ai-invoice-drafts')).status_code, 403)
        self.assertEqual(len(self.db.invoices.rows), 1)


if __name__ == '__main__':
    unittest.main()
