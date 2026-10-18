"""Safe failure categories without provider prose, new effects or uncertainty reset."""
import json
import unittest
from copy import deepcopy
from unittest.mock import AsyncMock, patch
import httpx
import pytest
from fastapi.testclient import TestClient
from services.ai_draft_extractor import OpenAIDraftExtractor, AIProviderResultNotReady
from routes.ai_assistant import _job_projection
from test_ai_create_receipts import BODY, USER, setup
from test_ai_draft_pipeline import app_for
from test_ai_provider_completion_integrity import provider_result, refused_result
from test_ai_provider_unknown_outcomes import transport_factory

PRIVATE = "synthetic-provider-private-content-never-display"
REFUSAL = refused_result()
REFUSAL["output"][0]["content"][1]["refusal"] = PRIVATE
CASES = [("provider_refused", REFUSAL), ("provider_incomplete", provider_result("incomplete")), ("provider_output_invalid", {"status": "completed", "output_text": PRIVATE})]

@pytest.mark.parametrize("category,response", CASES, ids=[category for category, _ in CASES])
def test_exact_categories_reject_valid_shortcut_for_refusal_and_incomplete(category, response):
    extractor=OpenAIDraftExtractor(api_key="synthetic")
    with pytest.raises(AIProviderResultNotReady) as caught:
        extractor._parse_output(deepcopy(response), source_type="photo_inventory")
    assert getattr(caught.value,"failure_category",None) == category
    assert PRIVATE not in str(caught.value)


@pytest.mark.parametrize("response", [[], {"output": PRIVATE}, {"output":[None]}, {"output":[{"content":[None]}]}, {"output_text":{}}, {"output_text":"[1, 2]"}, {"output_text":'{"broken": '+PRIVATE+'}'}],
                         ids=["array-envelope", "string-output", "null-message", "null-content", "object-text", "array-text", "broken-json"])
def test_malformed_envelope_and_structured_output_use_fixed_category(response):
    extractor=OpenAIDraftExtractor(api_key="synthetic")
    with pytest.raises(AIProviderResultNotReady) as caught:
        extractor._parse_output(response,source_type="invoice")
    assert caught.value.failure_category == "provider_output_invalid"
    assert PRIVATE not in str(caught.value)


class FailureParserTests(unittest.TestCase):
    def test_failed_or_unknown_status_is_not_misreported_as_incomplete(self):
        extractor=OpenAIDraftExtractor(api_key="synthetic")
        for response in [provider_result("failed"), provider_result("future_unknown"), {**provider_result(),"error":{"message":PRIVATE}}]:
            with self.assertRaises(AIProviderResultNotReady) as caught: extractor._parse_output(response,source_type="invoice")
            self.assertIsNone(getattr(caught.exception,"failure_category",None))
            self.assertNotIn(PRIVATE,str(caught.exception))

    def test_message_incomplete_has_its_own_safe_category(self):
        response=provider_result();response["output"]=[{"status":"incomplete","content":[]}]
        with self.assertRaises(AIProviderResultNotReady) as caught: OpenAIDraftExtractor(api_key="synthetic")._parse_output(response,source_type="invoice")
        self.assertEqual(caught.exception.failure_category,"provider_incomplete")

    def test_projection_does_not_publish_unrecognized_category(self):
        row={"id":"synthetic","source_type":"invoice","status":"extraction_failed","failure_category":PRIVATE}
        self.assertIsNone(_job_projection(row).get("failure_category"))
        self.assertNotIn(PRIVATE,json.dumps(_job_projection(row)))

class FailureTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_completed_pdf_stops_fallback_and_still_cleans_file(self):
        calls=[]
        def handler(request):
            calls.append((request.method,request.url.path))
            if request.method=="DELETE": return httpx.Response(200,json={"id":"file-test","deleted":True})
            if request.url.path=="/v1/files":return httpx.Response(200,json={"id":"file-test"})
            return httpx.Response(200,json={"status":"completed","output_text":PRIVATE})
        extractor=OpenAIDraftExtractor(api_key="synthetic")
        with patch("services.ai_draft_extractor.httpx.AsyncClient",side_effect=transport_factory(handler)), patch.object(extractor,"_extract_pdf_text",return_value="Enough source text for an unwanted second extraction.") as fallback:
            with self.assertRaises(AIProviderResultNotReady) as caught: await extractor.extract(source_type="invoice",prompt="Review",file_bytes=b"%PDF synthetic",mime_type="application/pdf")
        self.assertEqual(caught.exception.failure_category,"provider_output_invalid")
        self.assertEqual(calls,[("POST","/v1/files"),("POST","/v1/responses"),("DELETE","/v1/files/file-test")]);fallback.assert_not_called()

    async def test_invalid_http_json_is_safe_for_text_and_pdf(self):
        for pdf in (False,True):
            calls=[]
            def handler(request):
                calls.append(request.url.path)
                if request.method=="DELETE":return httpx.Response(200,json={"id":"file-test","deleted":True})
                if request.url.path=="/v1/files":return httpx.Response(200,json={"id":"file-test"})
                return httpx.Response(200,text=PRIVATE)
            extractor=OpenAIDraftExtractor(api_key="synthetic")
            with patch("services.ai_draft_extractor.httpx.AsyncClient",side_effect=transport_factory(handler)), patch.object(extractor,"_extract_pdf_text") as fallback:
                with self.assertRaises(AIProviderResultNotReady) as caught:
                    await extractor.extract(source_type="invoice",prompt="Review",**({"file_bytes":b"%PDF synthetic","mime_type":"application/pdf"} if pdf else {"text":"Synthetic source"}))
            self.assertEqual(caught.exception.failure_category,"provider_output_invalid");self.assertNotIn(PRIVATE,str(caught.exception));fallback.assert_not_called()
            self.assertEqual(calls.count("/v1/responses"),1)

class FailureRouteTests(unittest.TestCase):
    def test_categories_survive_receipts_replay_privacy_and_cannot_save(self):
        for category,response in CASES:
            db,_=setup();audit=[];extractor=OpenAIDraftExtractor(api_key="synthetic")
            with patch.object(extractor,"_responses",new=AsyncMock(return_value=deepcopy(response))) as provider, TestClient(app_for(db,USER,extractor=extractor,audit_sink=audit)) as client:
                first=client.post("/api/ai/draft-jobs",json=BODY);self.assertEqual(first.status_code,502)
                receipt=client.get("/api/ai/draft-jobs/create-receipts/"+BODY["idempotency_key"]);self.assertEqual(receipt.status_code,200)
                job=receipt.json()["job"];self.assertEqual(job.get("failure_category"),category);self.assertEqual(job["error_code"],"extractor_failed");self.assertEqual(job["status"],"extraction_failed");self.assertIsNone(job["draft_result"])
                replay=client.post("/api/ai/draft-jobs",json=BODY);self.assertTrue(replay.json()["create_replayed"]);self.assertEqual(replay.json()["job"],job)
                save=client.post("/api/ai/draft-jobs/"+job["id"]+"/official-save",json={"lane":"inventory_supply","expected_output_version":job["output_version"],"idempotency_key":"denied-save","items":[{"name":"Synthetic","review_status":"reviewed"}]});self.assertEqual(save.status_code,409)
                self.assertNotIn(PRIVATE,first.text+receipt.text+replay.text);self.assertEqual(provider.await_count,1)
            self.assertEqual(db["ai_usage_daily"].rows[0]["draft_jobs_created"],1);self.assertFalse(db["inventory"].rows if "inventory" in db else [])
            self.assertNotIn(PRIVATE,str(db["ai_draft_jobs"].rows));self.assertNotIn(PRIVATE,str(audit));self.assertEqual(next(row for row in audit if row["action"]=="ai.draft_job.extract")["metadata"]["failure_category"],category)
            with TestClient(app_for(db,{**USER,"id":"other"},extractor=extractor)) as other: self.assertEqual(other.get("/api/ai/draft-jobs/create-receipts/"+BODY["idempotency_key"]).status_code,404)


class WorkflowFailureReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_workflow_publication_returns_persisted_category_without_writes(self):
        from types import SimpleNamespace
        from core.ai_workflows import Coordinator, WORKFLOWS, COMMANDS
        for category,_ in CASES:
            stored={"status":"extraction_failed","failure_category":category,"error_code":"extractor_failed","draft_result":None}
            collections={WORKFLOWS:SimpleNamespace(find_one=AsyncMock(return_value={"id":"workflow","sources":[{"id":"source"}]})), COMMANDS:SimpleNamespace(find_one=AsyncMock(return_value={"state":"rejected"})), "ai_draft_jobs":SimpleNamespace(find_one=AsyncMock(return_value=stored))}
            class Db(dict):
                def __getattr__(self,key):return self[key]
            coordinator=Coordinator(Db(collections))
            async def transaction(callback):return await callback(None)
            coordinator.transaction=transaction
            result=await coordinator.finish_job({"workflow_id":"workflow","source_slot_id":"source","request_id":"original"},{"id":"job"},{"status":"draft_ready","failure_category":"changed"},USER)
            self.assertEqual(result,stored)
            self.assertEqual(collections["ai_draft_jobs"].find_one.await_args.args[0],{"id":"job","workflow_id":"workflow"})

    async def test_text_pdf_fallback_malformed_response_stops_before_page_request(self):
        extractor=OpenAIDraftExtractor(api_key="synthetic")
        with patch.object(extractor,"_extract_pdf_file",new=AsyncMock(side_effect=RuntimeError("known readability failure"))), patch.object(extractor,"_extract_pdf_text",return_value="Sufficient extracted text to use the existing PDF fallback path."), patch.object(extractor,"_responses",new=AsyncMock(return_value={"status":"completed","output_text":PRIVATE})) as responses, patch.object(extractor,"_render_pdf_pages_as_data_urls") as images:
            with self.assertRaises(AIProviderResultNotReady) as caught:await extractor._extract_pdf(source_type="invoice",prompt="Review",file_bytes=b"%PDF synthetic",filename="synthetic.pdf")
        self.assertEqual(caught.exception.failure_category,"provider_output_invalid");self.assertEqual(responses.await_count,1);images.assert_not_called()
