"""A6: possible accepted provider work stays unknown; no live I/O or auth override claims."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from services.ai_draft_extractor import AIProviderOutcomeUnknown, OpenAIDraftExtractor
from services.ai_file_cleanup import AIFileCleanupStateError
from test_ai_create_receipts import BODY, USER, setup
from test_ai_draft_pipeline import app_for

PRIVATE = 'synthetic-private-provider-detail'
RESULT = {'status': 'completed', 'output_text': json.dumps({'draft_inventory_candidates': [{'item_name': 'Synthetic broom', 'quantity': None}]})}


def transport_factory(handler):
    real = httpx.AsyncClient
    return lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs)


class ProviderUnknownTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_and_write_timeouts_are_unknown_and_redacted(self):
        for kind in [httpx.ReadTimeout, httpx.WriteTimeout]:
            calls = []
            def handler(request):
                calls.append((request.method, request.url.path))
                raise kind(PRIVATE, request=request)
            extractor = OpenAIDraftExtractor(api_key='synthetic-offline')
            with patch('services.ai_draft_extractor.httpx.AsyncClient', side_effect=transport_factory(handler)):
                with self.assertRaises(Exception) as caught:
                    await extractor.extract(source_type='invoice', prompt='Review', text='Synthetic source')
            self.assertEqual(type(caught.exception).__name__, 'AIProviderOutcomeUnknown')
            self.assertEqual(caught.exception.operation, 'responses')
            self.assertNotIn(PRIVATE, str(caught.exception))
            self.assertEqual(calls, [('POST', '/v1/responses')])

    async def test_connection_and_pool_timeouts_remain_distinct_predispatch_failures(self):
        for kind in [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout]:
            def handler(request): raise kind(PRIVATE, request=request)
            extractor = OpenAIDraftExtractor(api_key='synthetic-offline')
            with patch('services.ai_draft_extractor.httpx.AsyncClient', side_effect=transport_factory(handler)):
                with self.assertRaises(kind):
                    await extractor.extract(source_type='invoice', prompt='Review', text='Synthetic source')

    async def test_stream_and_protocol_failures_hold_each_provider_stage(self):
        for kind in (httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError):
            for stage in ('text', 'image', 'file_upload', 'pdf', 'pdf_text', 'pdf_images'):
                with self.subTest(kind=kind.__name__, stage=stage):
                    calls = []

                    def handler(request):
                        calls.append((request.method, request.url.path))
                        if request.method == 'DELETE':
                            return httpx.Response(200, json={'id': 'file-a6', 'deleted': True})
                        if request.url.path == '/v1/files' and stage != 'file_upload':
                            return httpx.Response(200, json={'id': 'file-a6'})
                        if stage in ('pdf_text', 'pdf_images'):
                            payload = json.loads(request.content)
                            if payload['input'][0]['content'][0]['type'] == 'input_file':
                                return httpx.Response(400, json={'error': 'Known unreadable PDF'})
                        raise kind(PRIVATE, request=request)

                    extractor = OpenAIDraftExtractor(api_key='synthetic-offline')
                    args = {'source_type': 'invoice', 'prompt': 'Review'}
                    if stage == 'text':
                        args['text'] = 'Synthetic source'
                    elif stage == 'image':
                        args.update(file_bytes=b'synthetic-image', mime_type='image/png')
                    else:
                        args.update(file_bytes=b'%PDF synthetic', mime_type='application/pdf')
                    with patch('services.ai_draft_extractor.httpx.AsyncClient', side_effect=transport_factory(handler)), \
                         patch.object(extractor, '_extract_pdf_text', return_value=(
                             '' if stage == 'pdf_images' else 'Sufficient synthetic text for the known readability fallback.'
                         )) as text, \
                         patch.object(extractor, '_render_pdf_pages_as_data_urls', return_value=['data:image/png;base64,eA==']) as images, \
                         patch.object(extractor, '_manual_pdf_review_payload') as manual:
                        with self.assertRaises(AIProviderOutcomeUnknown) as caught:
                            await extractor.extract(**args)
                    self.assertNotIn(PRIVATE, str(caught.exception))
                    self.assertEqual(caught.exception.operation, 'file_upload' if stage == 'file_upload' else 'responses')
                    expected = [('POST', '/v1/responses')]
                    if stage == 'file_upload':
                        expected = [('POST', '/v1/files')]
                    elif stage.startswith('pdf'):
                        expected = [('POST', '/v1/files'), ('POST', '/v1/responses'), ('DELETE', '/v1/files/file-a6')]
                        if stage in ('pdf_text', 'pdf_images'):
                            expected.append(('POST', '/v1/responses'))
                    self.assertEqual(calls, expected)
                    if stage not in ('pdf_text', 'pdf_images'):
                        text.assert_not_called()
                    if stage != 'pdf_images':
                        images.assert_not_called()
                    manual.assert_not_called()

    async def test_direct_pdf_timeout_stops_fallback_and_keeps_exact_file_cleanup(self):
        calls = []
        def handler(request):
            calls.append((request.method, request.url.path))
            if request.method == 'DELETE': return httpx.Response(200, json={'id':'file-a6','deleted':True})
            if request.url.path == '/v1/files': return httpx.Response(200, json={'id':'file-a6'})
            raise httpx.ReadTimeout(PRIVATE, request=request)
        extractor = OpenAIDraftExtractor(api_key='synthetic-offline')
        with patch('services.ai_draft_extractor.httpx.AsyncClient', side_effect=transport_factory(handler)), \
             patch.object(extractor, '_extract_pdf_text', return_value='Sufficient synthetic text for another request.') as text, \
             patch.object(extractor, '_render_pdf_pages_as_data_urls', return_value=['data:image/png;base64,eA==']) as images:
            with self.assertRaises(Exception) as caught:
                await extractor.extract(source_type='invoice', prompt='Review', file_bytes=b'%PDF synthetic', mime_type='application/pdf')
        self.assertEqual(type(caught.exception).__name__, 'AIProviderOutcomeUnknown')
        self.assertEqual(calls, [('POST','/v1/files'),('POST','/v1/responses'),('DELETE','/v1/files/file-a6')])
        text.assert_not_called(); images.assert_not_called()

    async def test_unknown_file_upload_does_not_guess_an_id_or_start_fallback(self):
        calls = []
        def handler(request):
            calls.append((request.method,request.url.path))
            raise httpx.ReadTimeout(PRIVATE,request=request)
        extractor=OpenAIDraftExtractor(api_key='synthetic-offline')
        with patch('services.ai_draft_extractor.httpx.AsyncClient',side_effect=transport_factory(handler)), \
             patch.object(extractor,'_extract_pdf_text',return_value='Sufficient synthetic fallback text.') as text:
            with self.assertRaises(Exception) as caught:
                await extractor.extract(source_type='invoice',prompt='Review',file_bytes=b'%PDF synthetic',mime_type='application/pdf')
        self.assertEqual(type(caught.exception).__name__,'AIProviderOutcomeUnknown')
        self.assertEqual(caught.exception.operation,'file_upload')
        self.assertEqual(calls,[('POST','/v1/files')]);text.assert_not_called()

    async def test_text_fallback_timeout_does_not_start_image_fallback(self):
        calls=[]
        def handler(request):
            calls.append((request.method,request.url.path))
            if request.method=='DELETE':return httpx.Response(200,json={'id':'file-a6','deleted':True})
            if request.url.path=='/v1/files':return httpx.Response(200,json={'id':'file-a6'})
            payload=json.loads(request.content)
            if payload['input'][0]['content'][0]['type']=='input_file':return httpx.Response(400,json={'error':'unreadable synthetic PDF'})
            raise httpx.ReadTimeout(PRIVATE,request=request)
        extractor=OpenAIDraftExtractor(api_key='synthetic-offline')
        with patch('services.ai_draft_extractor.httpx.AsyncClient',side_effect=transport_factory(handler)), \
             patch.object(extractor,'_extract_pdf_text',return_value='Sufficient synthetic fallback text for this PDF.'), \
             patch.object(extractor,'_render_pdf_pages_as_data_urls',return_value=['data:image/png;base64,eA==']) as images:
            with self.assertRaises(Exception) as caught:
                await extractor.extract(source_type='invoice',prompt='Review',file_bytes=b'%PDF synthetic',mime_type='application/pdf')
        self.assertEqual(type(caught.exception).__name__,'AIProviderOutcomeUnknown')
        self.assertEqual(sum(path=='/v1/responses' for _,path in calls),2)
        images.assert_not_called()

    async def test_image_fallback_timeout_cannot_become_a_manual_review_result(self):
        def handler(request): raise httpx.ReadTimeout(PRIVATE, request=request)
        extractor = OpenAIDraftExtractor(api_key='synthetic-offline')
        with patch('services.ai_draft_extractor.httpx.AsyncClient', side_effect=transport_factory(handler)), \
             patch.object(extractor, '_extract_pdf_file', new=AsyncMock(side_effect=RuntimeError('Known readability failure'))), \
             patch.object(extractor, '_extract_pdf_text', return_value=''), \
             patch.object(extractor, '_render_pdf_pages_as_data_urls', return_value=['data:image/png;base64,eA==']), \
             patch.object(extractor, '_manual_pdf_review_payload') as manual:
            with self.assertRaises(Exception) as caught:
                await extractor.extract(source_type='invoice',prompt='Review',file_bytes=b'%PDF synthetic',mime_type='application/pdf')
        self.assertEqual(type(caught.exception).__name__, 'AIProviderOutcomeUnknown')
        manual.assert_not_called()

    async def test_unknown_generation_is_preserved_when_cleanup_journal_write_also_fails(self):
        calls=[]
        def handler(request):
            calls.append(request.url.path)
            if request.url.path=='/v1/files': return httpx.Response(200,json={'id':'file-a6'})
            raise httpx.ReadTimeout(PRIVATE,request=request)
        lifecycle=AsyncMock()
        lifecycle.initial_cleanup.side_effect=AIFileCleanupStateError('Synthetic lost cleanup acknowledgement')
        extractor=OpenAIDraftExtractor(api_key='synthetic-offline')
        with patch('services.ai_draft_extractor.httpx.AsyncClient',side_effect=transport_factory(handler)):
            with self.assertRaises(Exception) as caught:
                await extractor.extract(source_type='invoice',prompt='Review',file_bytes=b'%PDF synthetic',mime_type='application/pdf',file_lifecycle=lifecycle)
        self.assertEqual(type(caught.exception).__name__,'AIProviderOutcomeUnknown')
        lifecycle.begin_upload.assert_awaited_once()
        lifecycle.register_file.assert_awaited_once_with('file-a6')
        lifecycle.initial_cleanup.assert_awaited_once_with('file-a6',extractor.delete_remote_file)
        self.assertEqual(calls,['/v1/files','/v1/responses'])

    async def test_predispatch_file_connection_failure_can_use_existing_known_fallback(self):
        calls=[]
        def handler(request):
            calls.append(request.url.path)
            if request.url.path=='/v1/files':raise httpx.ConnectTimeout(PRIVATE,request=request)
            return httpx.Response(200,json=RESULT)
        extractor=OpenAIDraftExtractor(api_key='synthetic-offline')
        with patch('services.ai_draft_extractor.httpx.AsyncClient',side_effect=transport_factory(handler)), \
             patch.object(extractor,'_extract_pdf_text',return_value='Sufficient synthetic fallback text for this PDF.'):
            result=await extractor.extract(source_type='invoice',prompt='Review',file_bytes=b'%PDF synthetic',mime_type='application/pdf')
        self.assertEqual(result['extraction_status'],'draft_ready')
        self.assertEqual(result['fallback_used'],'pdf_text')
        self.assertEqual(calls,['/v1/files','/v1/responses'])

    async def test_known_result_is_not_relabelled_unknown_when_cleanup_times_out(self):
        calls=[]
        def handler(request):
            calls.append((request.method,request.url.path))
            if request.method=='DELETE':raise httpx.ReadTimeout(PRIVATE,request=request)
            if request.url.path=='/v1/files':return httpx.Response(200,json={'id':'file-a6'})
            return httpx.Response(200,json=RESULT)
        extractor=OpenAIDraftExtractor(api_key='synthetic-offline')
        with patch('services.ai_draft_extractor.httpx.AsyncClient',side_effect=transport_factory(handler)):
            result=await extractor.extract(source_type='invoice',prompt='Review',file_bytes=b'%PDF synthetic',mime_type='application/pdf')
        self.assertEqual(result['extraction_status'],'draft_ready')
        self.assertEqual(calls,[('POST','/v1/files'),('POST','/v1/responses'),('DELETE','/v1/files/file-a6')])


class ProviderUnknownRouteTests(unittest.TestCase):
    def test_timeout_holds_exact_receipt_and_quota_without_new_provider_work(self):
        db,_=setup();calls=[]
        def handler(request):
            calls.append(request.url.path);raise httpx.ReadTimeout(PRIVATE,request=request)
        extractor=OpenAIDraftExtractor(api_key='synthetic-offline')
        with patch('services.ai_draft_extractor.httpx.AsyncClient',side_effect=transport_factory(handler)), \
             TestClient(app_for(db,USER,extractor=extractor)) as client:
            first=client.post('/api/ai/draft-jobs',json=BODY)
            self.assertEqual(first.status_code,502)
            self.assertEqual(first.json()['detail']['code'],'provider_outcome_unknown')
            self.assertNotIn(PRIVATE,first.text)
            for _ in range(2):
                receipt=client.get('/api/ai/draft-jobs/create-receipts/'+BODY['idempotency_key'])
                self.assertEqual(receipt.status_code,200)
                self.assertEqual(receipt.json()['job']['status'],'extraction_outcome_unknown')
                self.assertIsNone(receipt.json()['job'].get('completed_at'))
                self.assertIsNone(receipt.json()['job'].get('draft_result'))
            replay=client.post('/api/ai/draft-jobs',json=BODY)
            self.assertEqual(replay.status_code,201)
            self.assertTrue(replay.json()['create_replayed'])
            self.assertEqual(replay.json()['job'],receipt.json()['job'])
            changed=client.post('/api/ai/draft-jobs',json={**BODY,'prompt':'changed'})
            self.assertEqual(changed.status_code,409)
            jobid=receipt.json()['job']['id']
            save=client.post('/api/ai/draft-jobs/'+jobid+'/official-save',json={'lane':'inventory_supply','expected_output_version':receipt.json()['job']['output_version'],'idempotency_key':'no-save-unknown','items':[{'name':'Unconfirmed item','review_status':'reviewed'}]})
            self.assertEqual(save.status_code,409)
            self.assertIn('must be draft_ready', save.text)
        self.assertEqual(calls,['/v1/responses'])
        self.assertEqual(db['ai_usage_daily'].rows[0]['draft_jobs_created'],1)
        self.assertEqual(len(db['ai_draft_jobs'].rows),1)
        self.assertFalse(db['inventory'].rows if 'inventory' in db else [])
        self.assertNotIn(PRIVATE,str(db['ai_draft_jobs'].rows))
        with TestClient(app_for(db,{**USER,'id':'other'},extractor=extractor)) as client:
            self.assertEqual(client.get('/api/ai/draft-jobs/create-receipts/'+BODY['idempotency_key']).status_code,404)

    def test_uncertain_unknown_state_write_retains_the_original_claim_without_retry(self):
        for landed in (False, True):
            db,_=setup();calls=[];original=db['ai_draft_jobs'].update_one
            async def uncertain(query, update, **kwargs):
                if update.get('$set',{}).get('status')=='extraction_outcome_unknown':
                    if landed: await original(query,update,**kwargs)
                    raise RuntimeError('Synthetic lost state acknowledgement')
                return await original(query,update,**kwargs)
            db['ai_draft_jobs'].update_one=uncertain
            def handler(request): calls.append(request.url.path);raise httpx.ReadTimeout(PRIVATE,request=request)
            extractor=OpenAIDraftExtractor(api_key='synthetic-offline')
            with patch('services.ai_draft_extractor.httpx.AsyncClient',side_effect=transport_factory(handler)), \
                 TestClient(app_for(db,USER,extractor=extractor),raise_server_exceptions=False) as client:
                self.assertEqual(client.post('/api/ai/draft-jobs',json=BODY).status_code,500)
                receipt=client.get('/api/ai/draft-jobs/create-receipts/'+BODY['idempotency_key'])
                self.assertEqual(receipt.json()['job']['status'],'extraction_outcome_unknown' if landed else 'running')
                replay=client.post('/api/ai/draft-jobs',json=BODY)
                self.assertTrue(replay.json()['create_replayed'])
                self.assertEqual(replay.json()['job'],receipt.json()['job'])
            self.assertEqual(calls,['/v1/responses'])
            self.assertEqual(db['ai_usage_daily'].rows[0]['draft_jobs_created'],1)

    def test_predispatch_failure_stays_distinct_from_unknown(self):
        db,_=setup()
        def handler(request):raise httpx.ConnectTimeout(PRIVATE,request=request)
        extractor=OpenAIDraftExtractor(api_key='synthetic-offline')
        with patch('services.ai_draft_extractor.httpx.AsyncClient',side_effect=transport_factory(handler)), \
             TestClient(app_for(db,USER,extractor=extractor)) as client:
            self.assertEqual(client.post('/api/ai/draft-jobs',json=BODY).status_code,502)
            receipt=client.get('/api/ai/draft-jobs/create-receipts/'+BODY['idempotency_key'])
            self.assertEqual(receipt.json()['job']['status'],'extraction_failed')
        self.assertEqual(db['ai_usage_daily'].rows[0]['draft_jobs_created'],1)

    def test_pre_call_budget_refusal_makes_no_provider_request(self):
        db,_=setup();calls=[]
        def handler(request):calls.append(request.url.path);return httpx.Response(200,json=RESULT)
        extractor=OpenAIDraftExtractor(api_key='synthetic-offline')
        with patch.dict('os.environ',{'AI_DAILY_ESTIMATED_TOKEN_LIMIT':'1','AI_BUDGET_ENFORCEMENT_ENABLED':'true'}), \
             patch('services.ai_draft_extractor.httpx.AsyncClient',side_effect=transport_factory(handler)), \
             TestClient(app_for(db,USER,extractor=extractor)) as client:
            response=client.post('/api/ai/draft-jobs',json=BODY)
            self.assertEqual(response.status_code,429)
        self.assertEqual(calls,[])
        self.assertEqual(len(db['ai_draft_jobs'].rows),0)


if __name__=='__main__':unittest.main()
