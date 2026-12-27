"""Offline bridge behavior. Fake storage is not Mongo/normal-login acceptance."""
import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from core import ai_invoice_drafts as a
from core.invoice_create_receipts import create_or_replay

MISSING = object()


def get(obj, path):
    value = obj
    for key in path.split('.'):
        if not isinstance(value, dict):
            return MISSING
        value = value.get(key, MISSING)
    return value


def match(row, query):
    for key, condition in query.items():
        if key == '$or':
            if not any(match(row, q) for q in condition):
                return False
            continue
        value = get(row, key)
        if '.' in key and isinstance(row.get(key.split('.')[0]), list):
            first, rest = key.split('.', 1)
            if not any(match(v, {rest: condition}) for v in row[first]):
                return False
            continue
        if isinstance(condition, dict) and not any(k.startswith('$') for k in condition):
            if value != condition: return False
        elif isinstance(condition, dict):
            for op, expected in condition.items():
                if op == '$ne' and (value == expected or expected is None and value is MISSING):
                    return False
                elif op == '$elemMatch' and not any(match(v, expected) for v in (value if isinstance(value, list) else [])):
                    return False
                elif op == '$exists' and (value is not MISSING) != expected:
                    return False
                elif op == '$gte' and (value is MISSING or value < expected):
                    return False
                elif op == '$lte' and (value is MISSING or value > expected):
                    return False
                elif op not in {'$ne', '$elemMatch', '$exists', '$gte', '$lte'}:
                    raise AssertionError('Unsupported fake operator: ' + op)
        elif value is MISSING and condition is None:
            pass
        elif value != condition:
            return False
    return True


class Cursor:
    def __init__(self, rows): self.rows = rows
    def limit(self, _): return self
    def __aiter__(self): self.iterator=iter(deepcopy(self.rows));return self
    async def __anext__(self):
        try: return next(self.iterator)
        except StopIteration: raise StopAsyncIteration
    def sort(self, *args): return self
    async def to_list(self, length=None): return deepcopy(self.rows[:length])


class Collection:
    def __init__(self): self.rows = []; self.before_insert = None
    def find(self, query, projection=None): return Cursor([r for r in self.rows if match(r, query)])
    async def find_one(self, query, projection=None):
        for row in self.rows:
            if match(row, query):
                return deepcopy(row)
    async def count_documents(self, query): return sum(match(r,query) for r in self.rows)
    async def insert_one(self, row):
        if self.before_insert:
            await self.before_insert(row)
        if '_id' in row and any(r.get('_id') == row['_id'] for r in self.rows):
            raise DuplicateKeyError('unique test id')
        self.rows.append(deepcopy(row))
    async def update_one(self, query, update, **kwargs):
        for row in self.rows:
            if not match(row, query): continue
            positional = {key: next((i for i,v in enumerate(row[key]) if match(v, cond['$elemMatch'])), None) for key,cond in query.items() if isinstance(cond, dict) and '$elemMatch' in cond}
            for key, value in update.get('$set', {}).items():
                target = row
                path = key.split('.')
                for index, piece in enumerate(path[:-1]):
                    if piece == '$':
                        target = target[positional[path[index - 1]]]
                    else:
                        target = target.setdefault(piece, {})
                target[path[-1]] = deepcopy(value)
            return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)


class DB:
    def __init__(self): self.collections = {}
    def __getitem__(self, key): return self.collections.setdefault(key, Collection())
    def __getattr__(self, key): return self[key]


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = DB()
        self.user = {'id': 'manager', 'role': 'barn_manager', 'barn_id': 'barn', 'minor_status': 'adult'}
        self.scope = {'owner_id': 'payer', 'horse_id': 'horse', 'service_from': '2026-10-01', 'service_through': '2026-10-31'}
        self.generations, self.owner_calls = [], []
        self.db.users.rows = [deepcopy(self.user)]
        self.db.horses.rows = [{'id': 'horse', 'owner_id': 'payer', 'barn_id': 'barn'}]
        self.db.training.rows = [dict(id='training-one', barn_id='barn', horse_id='horse', date='2026-10-03', notes='private veterinary/operational note')]
        async def fresh(db, user):
            return await db.users.find_one({'id': user['id']}) or user
        async def adult(db, user, payer):
            if payer != 'payer': raise HTTPException(409, 'unavailable')
            return {'id': payer, 'role': 'horse_owner', 'minor_status': 'adult'}
        self.patches = [patch.dict('os.environ', {'AI_BILLING_DRAFTS_ENABLED': 'true'}),
            patch('core.ai_workflows.current_actor', fresh), patch.object(a.br, 'require_adult', adult)]
        for p in self.patches: p.start()
        self.bridge = a.Bridge(self.db, self.generate, self.owner)

    async def asyncTearDown(self):
        for p in reversed(self.patches): p.stop()

    async def generate(self, body, request, user, **kwargs):
        self.generations.append(body.model_dump())
        assert kwargs['billing_context']['preparation_id'].startswith('ai_bill_')
        sources = json.loads(body.source_text)['sources']
        assert 'private veterinary' not in body.source_text
        # Malicious model prices and foreign IDs must never become adopted fields.
        draft = {'draft_billing_lines': [{'source_key': s['source_key'], 'description': 'Reviewed horse training', 'quantity': 999, 'unit_amount': 1, 'paid': True, 'questions': ['Check agreed rate']} for s in sources] + [{'source_key': 'foreign', 'description': 'Hidden client'}]}
        job_key = 'ai_create_' + a.digest([user['barn_id'], user['id'], body.idempotency_key])
        await self.db.ai_draft_jobs.insert_one({'_id': job_key, 'id': 'job-one', 'barn_id': user['barn_id'], 'user_id': user['id'], 'source_type': body.source_type,
            'create_request_sha256': a.digest(body.model_dump(exclude={'idempotency_key'})), 'status': 'draft_ready', 'draft_result': draft})

    async def owner(self, body, request, user):
        from routes.billing import _compute_invoice
        self.owner_calls.append(body.model_dump())
        self.assertEqual(body.status, 'draft')
        self.assertFalse(body.attachment_refs)
        items, subtotal, discount, tax_rate, tax_amount, total = _compute_invoice(body)
        async def create(invoice_id, receipt_key, payload_hash):
            doc = {'_id': receipt_key, 'id': invoice_id, 'barn_id': user['barn_id'], 'created_by_user_id': user['id'], 'create_request_hash': payload_hash,
                'status': 'draft', 'sent_at': None, 'viewed_at': None, 'items': items, 'total': total, 'invoice_number': 'INV-0001'}
            await self.db.invoices.insert_one(doc)
            return deepcopy(doc)
        # Real owning receipt and money implementations, with no Send/payment.
        raw = body.model_dump(mode='json')
        return await create_or_replay(self.db, user, body.request_id, raw, create)

    async def prepared(self, refs=None):
        context = await self.bridge.context(self.user, a.Scope(**self.scope))
        body = a.Prepare(request_id='prepare_request_one', scope=a.Scope(**self.scope), sources=refs or [{k: r[k] for k in ('kind', 'id', 'version')} for r in context['sources']])
        return (await self.bridge.prepare(self.user, body, None))['preparation'], body

    async def reviewed(self, row, *, ids=None, request_id='review_request_one'):
        lines = []
        for unit in row['units']:
            if ids and unit['id'] not in ids: continue
            lines.append(dict(id=unit['id'], source_version=unit['evidence']['version'], disposition='reviewed', description='Training service', quantity='2', unit='sessions', unit_amount='25.00', rate_source_reference='Reviewed service agreement section 4', review_note='Agreed extra service, not included', billability_confirmed=True))
        body = a.Review(request_id=request_id, expected_version=row['version'], lines=lines)
        return (await self.bridge.review(self.user, row['id'], body))['preparation'], body

    def confirmation(self, row, *, ids=None, request_id='confirm_request_one'):
        return a.Confirm(request_id=request_id, expected_version=row['version'], units={u['id']:u['reviewed_version'] for u in row['units'] if not ids or u['id'] in ids}, confirm_unsent_drafts=True, issue_date='2026-10-17')

    async def test_a_young_riders_name_is_masked_for_the_provider_and_the_binding_still_holds(self):
        async def minors(db, reader):
            return [{'id': 'r-mia', 'barn_id': 'barn', 'full_name': 'Mia Lowe'}]
        self.db.training.rows[0]['description'] = 'Lesson for Mia Lowe'
        with patch.object(a, 'barn_minor_names', minors):
            row, _ = await self.prepared()
        sent = self.generations[0]['source_text']
        self.assertNotIn('Mia', sent)
        self.assertNotIn('Lowe', sent)
        self.assertIn('Lesson for the rider', sent)
        self.assertEqual(len(row['units']), 1)                                  # refresh_generation found its own job
        self.assertEqual(row['units'][0]['evidence']['label'], 'Lesson for Mia Lowe')  # the reviewer reads the record

    async def test_prepare_is_private_source_scoped_and_replay_never_regenerates(self):
        row, body = await self.prepared()
        self.assertEqual(len(row['units']), 1)
        self.assertNotIn('unit_amount', row['units'][0]['suggestion'])
        self.assertEqual(len(self.db.invoices.rows), 0)
        replay = await self.bridge.prepare(self.user, body, None)
        self.assertEqual(replay['preparation']['id'], row['id'])
        self.assertEqual(len(self.generations), 1)
        changed = body.model_copy(update={'scope': a.Scope(**{**self.scope, 'service_through': '2026-10-30'})})
        with self.assertRaises(HTTPException) as conflict:
            await self.bridge.prepare(self.user, changed, None)
        self.assertEqual(conflict.exception.detail['code'], 'ai_invoice_request_conflict')

    async def test_missing_rate_requires_explicit_review_before_any_invoice(self):
        row, _ = await self.prepared()
        u = row['units'][0]
        result = await self.bridge.review(self.user, row['id'], a.Review(request_id='missing_rate_review', expected_version=row['version'], lines=[dict(id=u['id'], source_version=u['evidence']['version'], disposition='reviewed', description='Training')]))
        self.assertEqual(result['command']['state'], 'rejected')
        self.assertEqual(self.owner_calls, [])
        self.assertEqual(self.db[a.COMMANDS].rows[0]['state'], 'rejected')

    async def test_confirm_uses_exact_human_values_and_normal_money_owner_once(self):
        row, _ = await self.prepared(); row, review = await self.reviewed(row)
        reviewed_replay = await self.bridge.review(self.user, row['id'], review)
        self.assertEqual(reviewed_replay['command']['state'], 'completed')
        confirm = self.confirmation(row)
        result = await self.bridge.confirm(self.user, row['id'], confirm, None)
        self.assertEqual(result['command']['state'], 'completed')
        invoice = self.db.invoices.rows[0]
        self.assertEqual(invoice['total'], 50)
        self.assertEqual(invoice['status'], 'draft'); self.assertIsNone(invoice['sent_at'])
        self.assertEqual(invoice['items'][0]['rate_basis'], 'issuer_reviewed_source')
        again = await self.bridge.confirm(self.user, row['id'], confirm, None)
        self.assertEqual(again['command']['outcomes'][0]['invoice_id'], invoice['id'])
        self.assertEqual(len(self.owner_calls), 1)

    async def test_source_change_invalidates_confirmation_and_allows_new_review(self):
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        self.db.training.rows[0]['date'] = '2026-10-04'
        changed = await self.bridge.confirm(self.user, row['id'], self.confirmation(row), None)
        self.assertEqual(changed['command']['state'], 'rejected')
        self.assertEqual(changed['command']['reason'], 'ai_invoice_evidence_changed')
        self.assertFalse(self.db[a.CLAIMS].rows)
        current = (await self.bridge.read(self.user, row['id']))['preparation']
        self.assertTrue(current['units'][0]['evidence_changed'])
        line = {**row['units'][0]['review'], 'source_version': current['units'][0]['current_evidence']['version']}
        renewed = await self.bridge.review(self.user, row['id'], a.Review(request_id='new_review_request', expected_version=row['version'], lines=[line]))
        self.assertNotEqual(renewed['preparation']['units'][0]['reviewed_version'], row['units'][0]['reviewed_version'])

    async def test_role_revocation_and_minor_cannot_read_or_confirm_financial_proposal(self):
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        for changes in ({'role': 'groom'}, {'role': 'trainer'}, {'role': 'barn_manager', 'minor_status': 'minor_13_to_17'}):
            self.db.users.rows[0].update(changes)
            with self.assertRaises(HTTPException) as denied:
                await self.bridge.confirm(self.user, row['id'], self.confirmation(row), None)
            self.assertEqual(denied.exception.status_code, 403)
        self.assertFalse(self.owner_calls)

    async def test_cross_client_source_and_trainer_agreement_are_not_adopted(self):
        self.db.training.rows[0]['horse_id'] = 'someone-elses-horse'
        with self.assertRaises(HTTPException) as denied:
            await self.bridge.evidence(self.user, a.Scope(**self.scope).model_dump(), 'training', 'training-one')
        self.assertEqual(denied.exception.status_code, 404)
        with self.assertRaises(HTTPException):
            await self.bridge.context(self.user, a.Scope(**{**self.scope, 'billing_agreement_id':'tba_private'}))
        self.assertFalse(self.generations)

    async def test_lost_owner_response_reconciles_without_second_create(self):
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        async def lose(*args):
            await self.owner(*args)
            raise OSError('lost response')
        self.bridge.create_invoice = lose
        result = await self.bridge.confirm(self.user, row['id'], self.confirmation(row), None)
        self.assertEqual(result['command']['state'], 'completed')
        self.assertEqual(result['command']['outcomes'][0]['invoice_number'], 'INV-0001')
        self.assertEqual(len(self.owner_calls), 1)
        self.assertEqual(len(self.db.invoices.rows), 1)

    async def test_unknown_before_invoice_stays_held_through_get_and_new_command(self):
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        self.bridge.create_invoice = AsyncMock(side_effect=OSError('uncertain owner call'))
        result = await self.bridge.confirm(self.user, row['id'], self.confirmation(row), None)
        self.assertEqual(result['command']['state'], 'pending')
        for _ in range(2):
            again = await self.bridge.command(self.user, row['id'], 'confirm_request_one')
            self.assertEqual(again['command']['outcomes'][0]['state'], 'outcome_unknown')
        denied = await self.bridge.confirm(self.user, row['id'], self.confirmation(result['preparation'], request_id='another_request_one'), None)
        self.assertEqual(denied['command']['state'], 'rejected')
        self.assertEqual(self.bridge.create_invoice.await_count, 1)

    async def test_partial_failure_preserves_success_and_new_review_retries_only_failed(self):
        self.db.training.rows.append(dict(id='training-two', barn_id='barn', horse_id='horse', date='2026-10-04'))
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        original = self.bridge.evidence
        calls = 0
        async def change_after_batch_preflight(*args):
            nonlocal calls
            calls += 1
            if calls == 4:
                raise HTTPException(409, 'current evidence no longer valid')
            return await original(*args)
        self.bridge.evidence = change_after_batch_preflight
        result = await self.bridge.confirm(self.user, row['id'], self.confirmation(row), None)
        self.assertEqual(result['command']['state'], 'partial')
        successful, failed = result['command']['outcomes']
        self.assertEqual(successful['state'], 'completed'); self.assertEqual(failed['state'], 'failed')
        self.bridge.evidence = original
        new, _ = await self.reviewed(result['preparation'], ids=[failed['unit_id']], request_id='review_failed_only')
        again = await self.bridge.confirm(self.user, row['id'], self.confirmation(new, ids=[failed['unit_id']], request_id='confirm_failed_only'), None)
        self.assertEqual(again['command']['state'], 'completed')
        self.assertEqual(len(self.db.invoices.rows), 2)
        self.assertEqual(self.db.invoices.rows[0]['id'], successful['invoice_id'])

    async def test_same_source_second_proposal_cannot_make_duplicate_even_in_wider_period(self):
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        await self.bridge.confirm(self.user, row['id'], self.confirmation(row), None)
        wider = {**self.scope, 'service_from':'2026-09-01'}
        evidence = await self.bridge.evidence(self.user, a.Scope(**wider).model_dump(), 'training', 'training-one')
        self.assertIn('previously_billed', evidence['flags'])
        self.assertIn('adoption_already_claimed', evidence['flags'])
        self.assertEqual(evidence['key'], row['units'][0]['id'])

    async def test_activated_lane_defaults_off_but_models_and_manual_owner_are_untouched(self):
        with patch.dict('os.environ', {'AI_BILLING_DRAFTS_ENABLED': ''}):
            with self.assertRaises(HTTPException) as held:
                await self.bridge.context(self.user, a.Scope(**self.scope))
            self.assertEqual(held.exception.detail['code'], 'ai_invoice_lane_unavailable')
        self.assertFalse(self.generations)

    async def test_real_billing_owner_adapter_creates_only_draft_with_audit(self):
        from routes import billing
        router = billing.build_router(db=self.db, get_current_user=lambda:self.user,
            list_collection=AsyncMock(), clean=lambda v:{k:x for k,x in v.items() if k != '_id'}, new_id=lambda:'fixed_unused_id')
        self.bridge.create_invoice = router.create_ai_invoice_draft
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        audit = AsyncMock()
        with patch.object(billing, 'next_invoice_number', AsyncMock(return_value='INV-0001')), patch.object(billing.audit, 'record', audit):
            result = await self.bridge.confirm(self.user, row['id'], self.confirmation(row), None)
        self.assertEqual(result['command']['state'], 'completed')
        doc = self.db.invoices.rows[0]
        self.assertEqual((doc['invoice_number'],doc['total'],doc['status']), ('INV-0001',50,'draft'))
        self.assertEqual(result['command']['outcomes'][0]['invoice_number'], doc['invoice_number'])
        self.assertIsNone(doc['sent_at']); self.assertIsNone(doc['viewed_at'])
        self.assertEqual(audit.await_count,1)
        self.assertEqual(audit.await_args.kwargs['action'],'invoice.created')
        self.assertFalse(self.db.notifications.rows)
        self.assertFalse(self.db.invoice_notice_attempts.rows)

    async def test_recorded_package_use_and_partial_month_remain_unresolved(self):
        self.db.lessons.rows = [{'id':'lesson-one','barn_id':'barn','horse_id':'horse','start_time':'2026-10-05T12:00:00Z',
            'completed':True,'package_credit_purchase_id':'already-paid-package','package_allocation_state':'completed'}]
        self.db.recurring_charges.rows = [{'id':'board','barn_id':'barn','owner_id':'payer','horse_id':'horse','items':[{'description':'Board','unit_amount':600}]}]
        context = await self.bridge.context(self.user,a.Scope(**self.scope))
        lesson = next(s for s in context['sources'] if s['kind']=='lesson')
        self.assertIn('included_service',lesson['flags'])
        partial = await self.bridge.evidence(self.user,a.Scope(**{**self.scope,'service_from':'2026-10-15'}).model_dump(),'recurring_charge','board')
        self.assertIn('partial_period_requires_manual_workflow',partial['flags'])
        self.db.invoices.rows=[{'id':'old-board','barn_id':'barn','recurring_charge_id':'board','period_key':'2026-10'}]
        full=await self.bridge.evidence(self.user,a.Scope(**self.scope).model_dump(),'recurring_charge','board')
        self.assertIn('previously_billed',full['flags'])

    async def test_catalog_and_generated_output_changes_reject_without_claim(self):
        row,_=await self.prepared(); u=row['units'][0]
        self.db.invoice_quick_items.rows=[{'id':'rate','barn_id':'barn','active':True,'unit_amount':25}]
        row,_=await self.reviewed(row)
        values={**row['units'][0]['review'],'catalog_item_id':'rate'}
        row=(await self.bridge.review(self.user,row['id'],a.Review(request_id='review_with_rate_ref',expected_version=row['version'],lines=[values])))['preparation']
        self.db.invoice_quick_items.rows[0]['unit_amount']=40
        result=await self.bridge.confirm(self.user,row['id'],self.confirmation(row),None)
        self.assertEqual(result['command']['reason'],'ai_invoice_evidence_changed')
        self.db.ai_draft_jobs.rows[0]['draft_result']['draft_billing_lines'][0]['description']='Changed by a late publisher'
        result=await self.bridge.confirm(self.user,row['id'],self.confirmation(row,request_id='after_output_change'),None)
        self.assertEqual(result['command']['reason'],'ai_invoice_output_changed')
        self.assertFalse(self.db[a.CLAIMS].rows)

    async def test_rejected_receipt_write_response_loss_is_read_only_reconcilable(self):
        row,_=await self.prepared();row,_=await self.reviewed(row)
        self.db.training.rows[0]['date']='2026-10-04'
        collection=self.db[a.COMMANDS]; original=collection.insert_one
        async def lose_after_insert(doc):
            await original(doc)
            raise OSError('lost rejection acknowledgment')
        collection.insert_one=lose_after_insert
        with self.assertRaises(OSError):
            await self.bridge.confirm(self.user,row['id'],self.confirmation(row),None)
        collection.insert_one=original
        read=await self.bridge.command(self.user,row['id'],'confirm_request_one')
        self.assertEqual(read['command']['state'],'rejected')
        self.assertFalse(self.owner_calls)
        self.assertFalse(self.db[a.CLAIMS].rows)

    async def test_same_request_concurrency_has_one_owner_and_read_does_not_downgrade(self):
        row,_=await self.prepared();row,_=await self.reviewed(row)
        entered,release=asyncio.Event(),asyncio.Event()
        async def held_owner(*args):
            result=await self.owner(*args);entered.set();await release.wait();raise OSError('original response lost')
        self.bridge.create_invoice=held_owner
        first=asyncio.create_task(self.bridge.confirm(self.user,row['id'],self.confirmation(row),None))
        await entered.wait()
        second=await self.bridge.confirm(self.user,row['id'],self.confirmation(row),None)
        self.assertEqual(second['command']['state'],'completed')
        release.set();last=await first
        self.assertEqual(last['command']['state'],'completed')
        self.assertEqual(last['preparation']['units'][0]['state'],'completed')
        self.assertEqual(len(self.owner_calls),1)

    async def test_generation_outcome_unknown_never_restarts_on_receipt_or_exact_post(self):
        async def unknown(*args,**kwargs):
            self.generations.append('possible-provider'); raise OSError('response missing')
        self.bridge.create_job=unknown
        context=await self.bridge.context(self.user,a.Scope(**self.scope))
        body=a.Prepare(request_id='unknown_prepare_request',scope=a.Scope(**self.scope),sources=[{k:r[k] for k in ('kind','id','version')} for r in context['sources']])
        with self.assertRaises(OSError): await self.bridge.prepare(self.user,body,None)
        row=self.db[a.PROPOSALS].rows[0]
        for _ in range(2):
            self.assertEqual((await self.bridge.prepare(self.user,body,None))['preparation']['state'],'preparing')
            self.assertEqual((await self.bridge.read(self.user,row['id']))['preparation']['state'],'preparing')
        self.assertEqual(self.generations,['possible-provider'])

    async def test_rejected_deferred_unselected_units_cannot_enter_owner_workflow(self):
        self.db.training.rows.append(dict(id='training-two',barn_id='barn',horse_id='horse',date='2026-10-04'))
        row,_=await self.prepared();selected=row['units'][0]['id']
        row,_=await self.reviewed(row,ids=[selected])
        unselected=next(u for u in row['units'] if u['id']!=selected)
        result=await self.bridge.confirm(self.user,row['id'],self.confirmation(row,ids=[selected]),None)
        self.assertEqual(len(self.db.invoices.rows),1)
        self.assertNotIn(unselected['id'],[d['items'][0]['ai_invoice_source_key'] for d in self.db.invoices.rows])

    async def test_generic_ai_routes_do_not_expose_or_generate_internal_financial_jobs(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from routes.ai_assistant import build_router
        row,_=await self.prepared()
        app=FastAPI();app.include_router(build_router(db=self.db,get_current_user=lambda:self.user,
            extractor=SimpleNamespace(extract=AsyncMock()),storage_client=SimpleNamespace(configured=lambda:True),audit_record=AsyncMock()))
        with TestClient(app) as client:
            self.assertEqual(client.get('/ai/draft-jobs/job-one').status_code,404)
            self.assertEqual(client.get('/ai/draft-jobs').json()['jobs'],[])
            self.assertEqual(client.get('/ai/draft-jobs/create-receipts/'+row['generation_key']).status_code,404)
            self.assertEqual(client.post('/ai/draft-jobs',json={'source_type':'billing_context','source_text':'Unscoped private billing','requested_output':'billing_invoice_preparation','idempotency_key':'bypass_request_123'}).status_code,403)
            self.assertEqual(client.post('/ai/draft-jobs/upload-intents',json={'source_type':'billing_context','filename':'context.txt','mime_type':'text/plain','byte_size':5}).status_code,403)
        self.assertEqual(len(self.generations),1)

    async def test_owner_duplicate_error_after_claim_remains_unknown(self):
        row,_=await self.prepared();row,_=await self.reviewed(row)
        self.bridge.create_invoice=AsyncMock(side_effect=DuplicateKeyError('owner write uncertain'))
        result=await self.bridge.confirm(self.user,row['id'],self.confirmation(row),None)
        self.assertEqual(result['command']['state'],'pending')
        self.assertEqual(result['command']['outcomes'][0]['state'],'outcome_unknown')
        self.assertEqual(len(self.db[a.CLAIMS].rows),1)

    async def test_ordinary_invoice_route_rejects_forged_ai_provenance_before_writes(self):
        from routes.billing import build_router,InvoiceIn
        router=build_router(db=self.db,get_current_user=lambda:self.user,list_collection=AsyncMock(),clean=lambda x:x,new_id=lambda:'unused')
        normal=next(r.endpoint for r in router.routes if r.path=='/invoices' and 'POST' in r.methods)
        body=InvoiceIn(owner_id='payer',status='draft',items=[{'description':'Forged','amount':10,'ai_invoice_source_key':'a'*64}])
        with self.assertRaises(HTTPException) as denied:
            await normal(body,None,self.user)
        self.assertEqual(denied.exception.status_code,422)
        self.assertFalse(self.db.invoices.rows)
        self.assertFalse(self.db.invoice_create_receipts.rows)

    async def test_private_receipts_reauthorize_creator_and_context(self):
        row,_=await self.prepared()
        # The synthetic freshness provider returns the actual requested account.
        self.db.users.rows.append({**self.user,'id':'other'})
        self.db.users.rows.append({**self.user,'id':'foreign','barn_id':'elsewhere'})
        for caller in ({**self.user,'id':'other'}, {**self.user,'id':'foreign','barn_id':'elsewhere'}):
            with self.assertRaises(HTTPException) as denied:
                await self.bridge.read(caller,row['id'])
            self.assertEqual(denied.exception.status_code,404)

    async def test_completed_outcome_fences_a_stale_other_unit_review(self):
        self.db.training.rows.append(dict(id='training-two',barn_id='barn',horse_id='horse',date='2026-10-04'))
        row,_=await self.prepared();row,_=await self.reviewed(row);first,second=[u['id'] for u in row['units']]
        entered=asyncio.Event()
        async def interrupt_after_owner(*args):
            await self.owner(*args);entered.set();await asyncio.Event().wait()
        self.bridge.create_invoice=interrupt_after_owner
        task=asyncio.create_task(self.bridge.confirm(self.user,row['id'],self.confirmation(row,ids=[first]),None))
        await entered.wait();task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        current=(await self.bridge.read(self.user,row['id']))['preparation']
        collection=self.db[a.PROPOSALS];original=collection.update_one
        async def interleave(query,changes,**kwargs):
            if 'stale_other_review' in changes.get('$set',{}).get('review_receipts',{}):
                completed=await self.bridge.command(self.user,row['id'],'confirm_request_one')
                self.assertEqual(next(u['state'] for u in completed['preparation']['units'] if u['id']==first),'completed')
            return await original(query,changes,**kwargs)
        collection.update_one=interleave
        line=next(u['review'] for u in current['units'] if u['id']==second)
        result=await self.bridge.review(self.user,row['id'],a.Review(request_id='stale_other_review',expected_version=current['version'],lines=[line]))
        self.assertEqual(result['command']['state'],'rejected')
        after=await self.bridge.command(self.user,row['id'],'confirm_request_one')
        self.assertEqual(next(u['state'] for u in after['preparation']['units'] if u['id']==first),'completed')
        self.assertEqual(len(self.owner_calls),1)

    async def test_completed_command_repairs_only_private_projection_after_publish_failure(self):
        row,_=await self.prepared();row,_=await self.reviewed(row)
        collection=self.db[a.PROPOSALS];original=collection.update_one
        async def fail_publication(query,changes,**kwargs):
            if 'units.$.state' in changes.get('$set',{}): raise OSError('publication interrupted')
            return await original(query,changes,**kwargs)
        collection.update_one=fail_publication
        with self.assertRaises(OSError): await self.bridge.confirm(self.user,row['id'],self.confirmation(row),None)
        self.assertEqual(self.db[a.PROPOSALS].rows[0]['units'][0]['state'],'pending')
        collection.update_one=original
        result=await self.bridge.command(self.user,row['id'],'confirm_request_one')
        self.assertEqual(result['command']['state'],'completed')
        self.assertEqual(result['preparation']['units'][0]['state'],'completed')
        self.assertEqual(len(self.owner_calls),1)

    def recurring(self,**changes):
        return dict(id='board',barn_id='barn',owner_id='payer',horse_id='horse',active=True,cadence='monthly',start_date='2026-10-01',day_of_month=1,
            items=[{'description':'Board','quantity':1,'unit_amount':600,'amount':600}],**changes)

    async def prepare_recurring(self):
        context=await self.bridge.context(self.user,a.Scope(**self.scope))
        e=next(x for x in context['sources'] if x['kind']=='recurring_charge')
        row,_=await self.prepared([{k:e[k] for k in ('kind','id','version')}]);return row

    async def test_source_trainer_binding_cannot_be_removed_by_facility_scope(self):
        for binding in [{'issuer_kind':'trainer_program'},{'trainer_program_id':'tbp_source'}, {'trainer_agreement_id':'tba_source'}, {'billing_agreement_id':'tba_source'}]:
            self.db.recurring_charges.rows=[self.recurring(**binding)]
            e=await self.bridge.evidence(self.user,a.Scope(**self.scope).model_dump(),'recurring_charge','board')
            self.assertIn('trainer_payee_adapter_required',e['flags']);self.assertEqual(e['configured_lines'],[])
        row=await self.prepare_recurring();row,body=await self.reviewed(row)
        self.assertEqual(row['units'][0]['state'],'unreviewed')
        self.assertFalse(self.owner_calls);self.assertFalse(self.db[a.CLAIMS].rows)

    async def test_recurring_period_payer_eligibility_and_unknown_locks_are_authoritative(self):
        base=self.recurring()
        self.db.recurring_charges.rows=[{**base,'payer_period_overrides':{'2026-10':{'binding':{'owner_id':'someone_else'}}}}]
        with self.assertRaises(HTTPException) as denied:
            await self.bridge.evidence(self.user,a.Scope(**self.scope).model_dump(),'recurring_charge','board')
        self.assertEqual(denied.exception.status_code,404)
        for delta,flag in [({'start_date':'2026-11-01'},'recurring_period_ineligible'),
                           ({'payer_assignment_id':'different_assignment'},'source_payer_binding_mismatch'),
                           ({'payer_period_locks':{'2026-10':{'invoice_id':'unknown_invoice'}}},'recurring_period_outcome_held'),
                           ({'pending_adjustments':[{'id':'unapplied_credit','amount':-10}]},'configured_adjustments_require_manual_workflow')]:
            self.db.recurring_charges.rows=[{**base,**delta}]
            e=await self.bridge.evidence(self.user,a.Scope(**self.scope).model_dump(),'recurring_charge','board')
            self.assertIn(flag,e['flags'])
        self.assertFalse(self.owner_calls)

    async def test_normal_owner_shares_recurring_period_fence_and_materializer_dedup(self):
        from routes import billing,recurring_charges as rc
        self.db.recurring_charges.rows=[self.recurring()]
        router=billing.build_router(db=self.db,get_current_user=lambda:self.user,list_collection=AsyncMock(),clean=lambda v:{k:x for k,x in v.items() if k!='_id'},new_id=lambda:'unused')
        self.bridge.create_invoice=router.create_ai_invoice_draft
        row=await self.prepare_recurring();row,_=await self.reviewed(row)
        with patch.object(billing,'next_invoice_number',AsyncMock(return_value='INV-0001')),patch.object(billing.audit,'record',AsyncMock()):
            result=await self.bridge.confirm(self.user,row['id'],self.confirmation(row),None)
            self.assertEqual(result['command']['state'],'completed',result)
            doc=self.db.invoices.rows[0]
            self.assertEqual((doc['source'],doc['recurring_charge_id'],doc['period_key'],doc['status']),('recurring','board','2026-10','draft'))
            self.assertEqual(self.db.recurring_charges.rows[0]['payer_period_locks']['2026-10']['invoice_id'],doc['id'])
            materializer=rc.build_router(db=self.db,get_current_user=lambda:self.user,clean=lambda v:v,new_id=lambda:'unused_materializer')
            run=next(r.endpoint for r in materializer.routes if r.name=='run_materializer')
            with patch.object(rc,'notify_owner_barn_invoice',AsyncMock(side_effect=AssertionError('Must not send'))) as notify:
                output=await run(rc.MaterializeIn(period='2026-10'),None,self.user)
                self.assertEqual(output['generated_count'],0);self.assertEqual(output['skipped_count'],1);notify.assert_not_awaited()
        self.assertEqual(len(self.db.invoices.rows),1)
        self.assertIsNone(doc['sent_at']);self.assertFalse(self.db.notifications.rows)

    async def test_materializer_cannot_cross_an_inflight_ai_owned_period_claim(self):
        from routes import billing,recurring_charges as rc
        self.db.recurring_charges.rows=[self.recurring()]
        router=billing.build_router(db=self.db,get_current_user=lambda:self.user,list_collection=AsyncMock(),clean=lambda v:{k:x for k,x in v.items() if k!='_id'},new_id=lambda:'unused')
        self.bridge.create_invoice=router.create_ai_invoice_draft
        row=await self.prepare_recurring();row,_=await self.reviewed(row)
        entered,release=asyncio.Event(),asyncio.Event();original=self.db.invoices.insert_one
        async def held_insert(doc):
            self.assertIn('2026-10',self.db.recurring_charges.rows[0]['payer_period_locks'])
            entered.set();await release.wait();return await original(doc)
        self.db.invoices.insert_one=held_insert
        with patch.object(billing,'next_invoice_number',AsyncMock(return_value='INV-0001')),patch.object(rc,'next_invoice_number',AsyncMock(return_value='INV-0002')),patch.object(billing.audit,'record',AsyncMock()):
            task=asyncio.create_task(self.bridge.confirm(self.user,row['id'],self.confirmation(row),None))
            await asyncio.wait_for(entered.wait(),2)
            self.assertFalse(self.db.invoices.rows)
            materializer=rc.build_router(db=self.db,get_current_user=lambda:self.user,clean=lambda v:v,new_id=lambda:'native_invoice')
            run=next(r.endpoint for r in materializer.routes if r.name=='run_materializer')
            try:
                with patch.object(rc,'notify_owner_barn_invoice',AsyncMock()) as notify:
                    output=await run(rc.MaterializeIn(period='2026-10'),None,self.user)
                    self.assertEqual(output['generated_count'],0)
                    self.assertEqual(output['held'][0]['reason'],'period_changed_or_billing_outcome_requires_review')
                    notify.assert_not_awaited()
            finally:
                release.set()
                result=await task
        self.assertEqual(result['command']['state'],'completed')
        self.assertEqual(len(self.db.invoices.rows),1)
        self.assertIsNone(self.db.invoices.rows[0]['sent_at'])

    async def test_native_period_winner_after_ai_preflight_stays_unknown_without_second_invoice(self):
        from routes import billing
        self.db.recurring_charges.rows=[self.recurring()]
        router=billing.build_router(db=self.db,get_current_user=lambda:self.user,list_collection=AsyncMock(),clean=lambda v:v,new_id=lambda:'unused')
        self.bridge.create_invoice=router.create_ai_invoice_draft
        row=await self.prepare_recurring();row,_=await self.reviewed(row)
        collection=self.db.recurring_charges;original=collection.update_one
        async def native_wins(query,changes,**kwargs):
            key='payer_period_locks.2026-10'
            if changes.get('$set',{}).get(key,{}).get('kind')=='ai_invoice_draft':
                await original({'id':'board',key:{'$exists':False}},{'$set':{key:{'invoice_id':'native_unknown','claimed_at':'synthetic'}}})
            return await original(query,changes,**kwargs)
        collection.update_one=native_wins
        with patch.object(billing,'next_invoice_number',AsyncMock(return_value='INV-0001')),patch.object(billing.audit,'record',AsyncMock()):
            result=await self.bridge.confirm(self.user,row['id'],self.confirmation(row),None)
        self.assertEqual(result['command']['state'],'pending')
        self.assertEqual(result['command']['outcomes'][0]['state'],'outcome_unknown')
        self.assertFalse(self.db.invoices.rows)
        self.assertEqual(self.db.recurring_charges.rows[0]['payer_period_locks']['2026-10']['invoice_id'],'native_unknown')
        again=await self.bridge.command(self.user,row['id'],'confirm_request_one')
        self.assertEqual(again['command']['state'],'pending')
        self.assertFalse(self.db.invoices.rows)

    async def test_two_preparations_racing_same_service_create_only_one_owned_draft(self):
        first,prepare=await self.prepared();first,_=await self.reviewed(first)
        second=(await self.bridge.prepare(self.user,prepare.model_copy(update={'request_id':'second_prepare_request'}),None))['preparation']
        second,_=await self.reviewed(second,request_id='second_review_request')
        entered=0;both=asyncio.Event()
        async def wait_at_claim(doc):
            nonlocal entered
            entered+=1
            if entered==2: both.set()
            await asyncio.wait_for(both.wait(),2)
        self.db[a.CLAIMS].before_insert=wait_at_claim
        results=await asyncio.gather(self.bridge.confirm(self.user,first['id'],self.confirmation(first),None),
            self.bridge.confirm(self.user,second['id'],self.confirmation(second,request_id='second_confirm_request'),None))
        self.assertEqual(sorted(r['command']['state'] for r in results),['completed','partial'])
        self.assertEqual(len(self.owner_calls),1);self.assertEqual(len(self.db.invoices.rows),1)
        self.assertEqual(len(self.db[a.CLAIMS].rows),1)
        loser=next(r for r in results if r['command']['state']=='partial')
        self.assertEqual(loser['command']['outcomes'][0]['reason'],'source_already_claimed')
        replay=await self.bridge.command(self.user,loser['preparation']['id'],loser['command']['request_id'])
        self.assertEqual(replay['command']['state'],'partial');self.assertEqual(len(self.owner_calls),1)

    async def test_dedicated_model_request_keeps_persistence_policy_and_has_no_price_schema(self):
        from services.ai_draft_extractor import OpenAIDraftExtractor
        extractor=OpenAIDraftExtractor(api_key='synthetic-offline-only')
        response={'status':'completed','output_text':json.dumps({'draft_billing_lines':[{'source_key':'a'*64,'description':'Recorded training','questions':['Confirm service basis']} ]})}
        with patch.object(extractor,'_responses',AsyncMock(return_value=response)) as capture:
            result=await extractor.extract(source_type='billing_context',text='Selected facts only',prompt='Review factual description')
        sent=capture.await_args.args[0]
        self.assertIs(sent['store'],False)
        request_text=sent['input'][0]['content'][0]['text']
        self.assertIn('"draft_billing_lines"',request_text)
        self.assertIn('rate_or_billability_decision',request_text)
        self.assertNotIn('"unit_amount"',request_text)
        self.assertEqual(result['draft_billing_lines'][0]['source_key'],'a'*64)
        self.assertTrue(result['draft_only']);self.assertTrue(result['review_required'])

    async def test_fractional_cent_review_is_terminal_rejected_before_adoption(self):
        row,_=await self.prepared();u=row['units'][0]
        line=dict(id=u['id'],source_version=u['evidence']['version'],disposition='reviewed',description='One session',quantity='0.5',unit='session',unit_amount='0.01',rate_source_reference='Agreed rate',billability_confirmed=True)
        result=await self.bridge.review(self.user,row['id'],a.Review(request_id='fractional_cent_review',expected_version=row['version'],lines=[line]))
        self.assertEqual(result['command']['state'],'rejected')
        self.assertEqual(result['preparation']['units'][0]['state'],'unreviewed')
        self.assertFalse(self.db[a.CLAIMS].rows);self.assertFalse(self.owner_calls)
        line.update(quantity='1',unit_amount='25')
        fixed=await self.bridge.review(self.user,row['id'],a.Review(request_id='corrected_cent_review',expected_version=row['version'],lines=[line]))
        self.assertEqual(fixed['command']['state'],'completed')

    async def test_internal_generation_uses_existing_usage_receipt_once(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from routes.ai_assistant import build_router
        async def extract(**kwargs):
            self.assertEqual(kwargs['source_type'],'billing_context')
            context=json.loads(kwargs['text'])
            self.assertNotIn('payer',kwargs['text']);self.assertNotIn('private veterinary',kwargs['text'])
            return {'draft_billing_lines':[{'source_key':s['source_key'],'description':'Factual session','questions':['Review agreed rate']} for s in context['sources']]}
        extractor=SimpleNamespace(extract=AsyncMock(side_effect=extract),configured=lambda:True)
        app=FastAPI();app.include_router(build_router(db=self.db,get_current_user=lambda:self.user,extractor=extractor,
            storage_client=SimpleNamespace(configured=lambda:True),audit_record=AsyncMock(),create_invoice=self.owner))
        with TestClient(app) as client:
            response=client.post('/billing/ai-invoice-drafts/context',json=self.scope)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.headers['cache-control'],'no-store, private')
            sources=[{k:s[k] for k in ('kind','id','version')} for s in response.json()['sources']]
            body={'request_id':'pipeline_generation_request','scope':self.scope,'sources':sources}
            result=client.post('/billing/ai-invoice-drafts',json=body)
            self.assertEqual(result.status_code,201,result.text)
            self.assertEqual(result.json()['preparation']['generation_status'],'draft_ready')
            self.assertEqual(result.json()['preparation']['units'][0]['suggestion']['description'],'Factual session')
            again=client.post('/billing/ai-invoice-drafts',json=body)
            self.assertEqual(again.status_code,201,again.text)
            self.assertEqual(client.get('/billing/ai-invoice-drafts/create-receipts/pipeline_generation_request').status_code,200)
        self.assertEqual(extractor.extract.await_count,1)
        self.assertEqual(len(self.db.ai_usage_daily.rows),1)
        self.assertEqual(self.db.ai_usage_daily.rows[0]['draft_jobs_created'],1)
        self.assertEqual(self.db.ai_usage_daily.rows[0]['by_source_type']['billing_context']['draft_jobs_created'],1)
        self.assertEqual(len(self.db.ai_draft_jobs.rows),1)
        self.assertFalse(self.db.invoices.rows)

    async def test_capability_names_default_off_and_manual_path_without_model_activation(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from routes.ai_invoice_drafts import build_router
        app=FastAPI();app.include_router(build_router(db=self.db,get_current_user=lambda:self.user,create_job=self.generate,create_invoice=self.owner,provider_configured=True))
        with patch.dict('os.environ',{'AI_BILLING_DRAFTS_ENABLED':'false'}),TestClient(app) as client:
            data=client.get('/billing/ai-invoice-drafts/capabilities').json()
            self.assertEqual(data['lane'],'billing_invoice_preparation')
            self.assertFalse(data['available']);self.assertEqual(data['manual_path'],'/billing')
        self.assertFalse(self.generations)


class RecoveryTests(unittest.TestCase):
    def test_exact_pending_confirm_and_raw_unfinished_rate_survive_validation(self):
        from core.recovery_ai_invoice import validate
        pending = a.Confirm(request_id='retain_exact_request', expected_version='a'*64, units={'u':'b'*64}, confirm_unsent_drafts=True, issue_date='2026-10-17').model_dump()
        raw = {'scope': {'service_from':'not finished'}, 'edits': {'u':{'unit_amount':'1.', 'quantity':'', 'description':'Private raw input'}},
               'pendingConfirmation': {'action':'confirm','body':pending}}
        original = deepcopy(raw); validate(raw); self.assertEqual(raw, original)
        with self.assertRaises(HTTPException):
            validate({**raw, 'secret_url':'https://example.invalid'})


if __name__ == '__main__': unittest.main()

class PreparationNavigationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = BridgeTests.asyncSetUp
    asyncTearDown = BridgeTests.asyncTearDown
    prepared = BridgeTests.prepared
    generate = BridgeTests.generate
    owner = BridgeTests.owner
    async def test_owned_list_filters_actor_barn_and_current_scope_without_writes(self):
        row, _ = await self.prepared()
        stored = self.db[a.PROPOSALS].rows[0]
        for changes in ({'_id': 'same-barn-other', 'id': 'same-barn-other', 'user_id': 'other'},
                        {'_id': 'foreign', 'id': 'foreign', 'barn_id': 'foreign'},
                        {'_id': 'payer-changed', 'id': 'payer-changed', 'scope': {**stored['scope'], 'owner_id': 'unavailable'}}):
            self.db[a.PROPOSALS].rows.append({**deepcopy(stored), **changes})
        before = deepcopy(self.db[a.PROPOSALS].rows)
        result = await self.bridge.list_owned(self.user)
        self.assertEqual([r['id'] for r in result['preparations']], [row['id']])
        self.assertEqual(set(result['preparations'][0]), {'id', 'state', 'service_from', 'service_through', 'updated_at', 'unit_count', 'completed_count'})
        self.assertEqual(self.db[a.PROPOSALS].rows, before)
        self.assertEqual(len(self.generations), 1); self.assertEqual(self.owner_calls, [])

    async def test_list_requires_current_adult_issuer_and_activation(self):
        await self.prepared()
        for change in ({'role': 'groom'}, {'minor_status': 'minor_13_to_17'}, {'disabled': True}):
            self.db.users.rows[0] = {**self.user, **change}
            with self.assertRaises(HTTPException): await self.bridge.list_owned(self.user)
        self.db.users.rows[0] = deepcopy(self.user)
        with patch.dict('os.environ', {'AI_BILLING_DRAFTS_ENABLED': 'false'}):
            with self.assertRaises(HTTPException): await self.bridge.list_owned(self.user)

    async def test_list_route_private_projection_and_no_generation_refresh(self):
        import httpx
        from fastapi import FastAPI
        from routes.ai_invoice_drafts import build_router
        await self.prepared()
        self.db[a.PROPOSALS].rows[0]['state'] = 'preparing'
        before = deepcopy(self.db[a.PROPOSALS].rows)
        async def auth(): return self.user
        app = FastAPI(); app.include_router(build_router(db=self.db, get_current_user=auth, create_job=self.generate, create_invoice=self.owner))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/billing/ai-invoice-drafts')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['cache-control'], 'no-store, private')
        self.assertEqual(response.json()['preparations'][0]['state'], 'preparing')
        self.assertEqual(self.db[a.PROPOSALS].rows, before)
        self.assertNotIn('private veterinary', response.text)
        self.assertNotIn('generation_body', response.text)


class UnavailableSourceReceiptTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = BridgeTests.asyncSetUp
    asyncTearDown = BridgeTests.asyncTearDown
    prepared = BridgeTests.prepared
    reviewed = BridgeTests.reviewed
    confirmation = BridgeTests.confirmation
    generate = BridgeTests.generate
    owner = BridgeTests.owner
    recurring = BridgeTests.recurring

    async def test_effective_payer_changed_rejects_exact_command_and_history_remains_readable(self):
        self.db.recurring_charges.rows = [self.recurring()]
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        unit = next(u for u in row['units'] if u['evidence']['kind'] == 'recurring_charge')
        body = self.confirmation(row, ids=[unit['id']])
        self.db.recurring_charges.rows[0]['payer_period_overrides'] = {'2026-10': {'binding': {'owner_id': 'different_private_payer'}}}
        result = await self.bridge.confirm(self.user, row['id'], body, None)
        self.assertEqual(result['command']['state'], 'rejected')
        self.assertEqual(result['command']['reason'], 'ai_invoice_evidence_changed')
        receipt = await self.bridge.command(self.user, row['id'], body.request_id)
        self.assertEqual(receipt['command'], result['command'])
        self.assertEqual((await self.bridge.confirm(self.user, row['id'], body, None))['command'], result['command'])
        current = (await self.bridge.read(self.user, row['id']))['preparation']
        missing = next(u for u in current['units'] if u['id'] == unit['id'])
        available = next(u for u in current['units'] if u['id'] != unit['id'])
        self.assertIsNone(missing['current_evidence']); self.assertTrue(missing['evidence_changed'])
        self.assertIsNotNone(available['current_evidence'])
        self.assertNotIn('different_private_payer', json.dumps(current))
        self.assertEqual(current['scope'], row['scope'])
        self.assertFalse(self.owner_calls); self.assertFalse(self.db[a.CLAIMS].rows); self.assertFalse(self.db.invoices.rows)

    async def test_source_disappearing_before_review_is_terminal_without_review_adoption(self):
        row, _ = await self.prepared(); before = deepcopy(self.db[a.PROPOSALS].rows)
        self.db.training.rows.clear()
        result = await self.bridge.review(self.user, row['id'], a.Review(request_id='missing_source_review', expected_version=row['version'], lines=[{
            'id': row['units'][0]['id'], 'source_version': row['units'][0]['evidence']['version'], 'disposition': 'reviewed',
            'description': 'Retained description', 'quantity': '1', 'unit': 'session', 'unit_amount': '25',
            'rate_source_reference': 'Original agreed source', 'billability_confirmed': True}]))
        self.assertEqual(result['command']['state'], 'rejected')
        self.assertEqual(result['command']['reason'], 'ai_invoice_evidence_changed')
        self.assertEqual((await self.bridge.command(self.user,row['id'],'missing_source_review'))['command'], result['command'])
        self.assertEqual(self.db[a.PROPOSALS].rows, before); self.assertFalse(self.owner_calls)

    async def test_owned_history_missing_receipt_is_not_fabricated(self):
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        self.db.training.rows.clear()
        with self.assertRaises(HTTPException) as missing:
            await self.bridge.command(self.user,row['id'],'historical_missing_command')
        self.assertEqual(missing.exception.detail['code'], 'ai_invoice_receipt_missing')
        self.assertFalse(any(r['request_id']=='historical_missing_command' for r in self.db[a.COMMANDS].rows))
        current = (await self.bridge.read(self.user,row['id']))['preparation']
        self.assertIsNone(current['units'][0]['current_evidence']); self.assertFalse(self.owner_calls)

    async def test_existing_unknown_owner_stays_pending_after_source_disappears(self):
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        self.bridge.create_invoice = AsyncMock(side_effect=OSError('unknown owner outcome'))
        body = self.confirmation(row)
        first = await self.bridge.confirm(self.user,row['id'],body,None)
        self.assertEqual(first['command']['state'],'pending')
        self.db.training.rows.clear()
        again = await self.bridge.confirm(self.user,row['id'],body,None)
        self.assertEqual(again['command']['state'],'pending')
        self.assertEqual(again['command']['outcomes'][0]['state'],'outcome_unknown')
        self.assertEqual(self.bridge.create_invoice.await_count,1)

    async def test_ownership_and_scope_denials_never_become_rejected_receipts(self):
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        before = deepcopy(self.db[a.COMMANDS].rows)
        for change in ({'role':'groom'},{'minor_status':'minor_13_to_17'},{'barn_id':'foreign'}):
            self.db.users.rows[0] = {**self.user,**change}
            with self.assertRaises(HTTPException): await self.bridge.confirm(self.user,row['id'],self.confirmation(row),None)
            self.assertEqual(self.db[a.COMMANDS].rows,before)
        self.db.users.rows[0] = deepcopy(self.user)
        self.db.horses.rows[0]['owner_id'] = 'different_private_payer'
        with self.assertRaises(HTTPException): await self.bridge.read(self.user,row['id'])
        self.assertEqual(self.db[a.COMMANDS].rows,before); self.assertFalse(self.owner_calls)

    async def test_read_does_not_swallow_current_authority_failure_during_evidence_refresh(self):
        row, _ = await self.prepared()
        for code,status in [('actor_revoked',403),('subject_revoked',404),('payer_assignment_changed',409)]:
            self.bridge.evidence = AsyncMock(side_effect=HTTPException(status,{'code':code,'message':'not permitted'}))
            with self.assertRaises(HTTPException) as denied: await self.bridge.read(self.user,row['id'])
            self.assertEqual(denied.exception.detail['code'],code)
        self.assertFalse(self.owner_calls)

    async def test_source_rejection_race_does_not_overwrite_an_existing_pending_command(self):
        row, _ = await self.prepared(); row, _ = await self.reviewed(row)
        body = self.confirmation(row); self.db.training.rows.clear()
        collection = self.db[a.COMMANDS]
        async def winner_before_rejection(document):
            if document.get('state') == 'rejected':
                collection.rows.append({**deepcopy(document),'state':'pending','outcomes':{}})
        collection.before_insert = winner_before_rejection
        result = await self.bridge.confirm(self.user,row['id'],body,None)
        self.assertEqual(result['command']['state'],'pending')
        self.assertEqual(sum(r['request_id']==body.request_id for r in collection.rows),1)
        self.assertFalse(self.owner_calls); self.assertFalse(self.db[a.CLAIMS].rows)


def test_the_model_is_told_it_decides_no_settlement_and_no_action_against_a_person():
    # FF-38-R008. Read from the request a preparation really sends, not from the source.
    async def sent():
        case = BridgeTests()
        await case.asyncSetUp()
        try:
            await case.prepared()
        finally:
            await case.asyncTearDown()
        return case.generations

    (request,) = asyncio.run(sent())
    assert 'Never decide billability, rates, payment, debt, settlement, or any action against a person.' in request['prompt']
