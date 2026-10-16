"""Provider status is authoritative even when partial output is valid JSON.

No live provider, storage or database is used. Route tests use the existing
in-memory audit store; transport tests intercept every OpenAI request.
"""
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from services.ai_draft_extractor import OpenAIDraftExtractor
from test_ai_draft_pipeline import FakeDb, app_for


TEXT = json.dumps({"draft_inventory_candidates": [{
    "item_name": "Synthetic broom", "category": "tools", "quantity": 1,
}], "draft_only": False, "review_required": False})


def provider_result(status="completed"):
    return {"status": status, "output_text": TEXT, "output": []}


def refused_result():
    return {"status": "completed", "output_text": TEXT, "output": [{
        "type": "message", "status": "completed", "content": [
            {"type": "output_text", "text": TEXT},
            {"type": "refusal", "refusal": "private synthetic refusal detail"},
        ],
    }]}


class ProviderCompletionParsingTests(unittest.TestCase):
    def setUp(self):
        self.extractor = OpenAIDraftExtractor(api_key="synthetic-offline")

    def test_parseable_incomplete_response_is_not_a_completed_draft(self):
        response = provider_result("incomplete")
        response["incomplete_details"] = {"reason": "max_output_tokens"}
        with self.assertRaisesRegex(RuntimeError, "not complete"):
            self.extractor._parse_output(response, source_type="invoice")

    def test_other_noncompleted_response_states_cannot_be_salvaged(self):
        for status in ("failed", "cancelled", "queued", "in_progress", "future_unknown", None):
            with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, "not complete"):
                self.extractor._parse_output(provider_result(status), source_type="invoice")

    def test_incomplete_message_is_rejected_even_when_response_says_completed(self):
        for status in ("incomplete", "in_progress"):
            response = provider_result()
            response["output"] = [{"type": "message", "status": status, "content": [
                {"type": "output_text", "text": TEXT},
            ]}]
            with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, "not complete"):
                self.extractor._parse_output(response, source_type="invoice")

    def test_refusal_cannot_be_hidden_by_valid_text_or_output_text_shortcut(self):
        for shortcut in (True, False):
            response = refused_result()
            if not shortcut:
                response.pop("output_text")
            with self.subTest(shortcut=shortcut):
                with self.assertRaisesRegex(RuntimeError, "refused") as caught:
                    self.extractor._parse_output(response, source_type="invoice")
                self.assertNotIn("private synthetic refusal detail", str(caught.exception))

    def test_provider_error_cannot_be_hidden_by_valid_text(self):
        response = provider_result()
        response["error"] = {"code": "server_error", "message": "private provider detail"}
        with self.assertRaisesRegex(RuntimeError, "not complete") as caught:
            self.extractor._parse_output(response, source_type="invoice")
        self.assertNotIn("private provider detail", str(caught.exception))

    def test_incomplete_details_cannot_be_hidden_by_completed_status(self):
        response = provider_result()
        response["incomplete_details"] = {"reason": "max_output_tokens"}
        with self.assertRaisesRegex(RuntimeError, "not complete"):
            self.extractor._parse_output(response, source_type="invoice")

    def test_completed_response_keeps_normal_review_required_output(self):
        for include_status in (True, False):
            response = provider_result()
            if not include_status:
                response.pop("status")  # Existing local parser callers omit provider metadata.
            with self.subTest(include_status=include_status):
                result = self.extractor._parse_output(response, source_type="invoice")
                self.assertTrue(result["draft_only"])
                self.assertTrue(result["review_required"])
                self.assertEqual(result["draft_inventory_candidates"][0]["item_name"], "Synthetic broom")


class ProviderCompletionPdfTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_pdf_incomplete_or_refusal_stops_fallback_and_attempts_file_cleanup(self):
        real_client = httpx.AsyncClient
        for response_body in (provider_result("incomplete"), refused_result()):
            calls = []

            def transport(request):
                calls.append((request.method, request.url.path))
                if request.method == "DELETE":
                    return httpx.Response(200, json={"deleted": True})
                if request.url.path == "/v1/files":
                    return httpx.Response(200, json={"id": "file-synthetic"})
                return httpx.Response(200, json=response_body)

            extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
            with patch("services.ai_draft_extractor.httpx.AsyncClient", side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(transport), **kwargs)), \
                 patch.object(extractor, "_extract_pdf_text", return_value="Synthetic text long enough to run another extraction") as text_fallback, \
                 patch.object(extractor, "_render_pdf_pages_as_data_urls", return_value=[]) as image_fallback:
                with self.subTest(response=response_body["status"]), self.assertRaises(RuntimeError):
                    await extractor.extract(source_type="invoice", prompt="Review only", file_bytes=b"%PDF synthetic", mime_type="application/pdf", filename="audit.pdf")
            self.assertEqual(calls, [("POST", "/v1/files"), ("POST", "/v1/responses"), ("DELETE", "/v1/files/file-synthetic")])
            text_fallback.assert_not_called()
            image_fallback.assert_not_called()

    async def test_text_fallback_incomplete_stops_before_image_fallback(self):
        extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
        with patch.object(extractor, "_extract_pdf_file", new=AsyncMock(side_effect=RuntimeError("Synthetic file failure"))), \
             patch.object(extractor, "_extract_pdf_text", return_value="Synthetic extracted text long enough for the text fallback path."), \
             patch.object(extractor, "_responses", new=AsyncMock(return_value=provider_result("incomplete"))) as responses, \
             patch.object(extractor, "_render_pdf_pages_as_data_urls", return_value=[]) as images:
            with self.assertRaisesRegex(RuntimeError, "not complete"):
                await extractor._extract_pdf(source_type="invoice", prompt="Review", file_bytes=b"synthetic", filename="audit.pdf")
        self.assertEqual(responses.await_count, 1)
        images.assert_not_called()

    async def test_image_fallback_incomplete_is_not_reported_as_ready(self):
        extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
        with patch.object(extractor, "_extract_pdf_file", new=AsyncMock(side_effect=RuntimeError("Synthetic file failure"))), \
             patch.object(extractor, "_extract_pdf_text", return_value=""), \
             patch.object(extractor, "_render_pdf_pages_as_data_urls", return_value=["data:image/png;base64,c3ludGhldGlj"]), \
             patch.object(extractor, "_responses", new=AsyncMock(return_value=provider_result("incomplete"))):
            with self.assertRaisesRegex(RuntimeError, "not complete"):
                await extractor._extract_pdf(source_type="invoice", prompt="Review", file_bytes=b"synthetic", filename="audit.pdf")

    async def test_ordinary_pdf_file_failure_still_allows_completed_text_fallback(self):
        extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
        with patch.object(extractor, "_extract_pdf_file", new=AsyncMock(side_effect=RuntimeError("Synthetic transport failure"))), \
             patch.object(extractor, "_extract_pdf_text", return_value="Synthetic extracted text long enough for the text fallback path."), \
             patch.object(extractor, "_responses", new=AsyncMock(return_value=provider_result())):
            result = await extractor._extract_pdf(source_type="invoice", prompt="Review", file_bytes=b"synthetic", filename="audit.pdf")
        self.assertEqual(result["extraction_status"], "draft_ready")
        self.assertEqual(result["fallback_used"], "pdf_text")
        self.assertTrue(result["review_required"])


class ProviderCompletionRouteTests(unittest.TestCase):
    def test_incomplete_or_refused_job_is_failed_cannot_save_and_replay_never_regenerates(self):
        for response_body in (provider_result("incomplete"), refused_result()):
            db = FakeDb()
            actor = {"id": "reviewer-1", "role": "barn_manager", "barn_id": "barn-1"}
            extractor = OpenAIDraftExtractor(api_key="synthetic-offline")
            request = {"idempotency_key": "synthetic-completion-check", "source_type": "invoice", "source_text": "Synthetic broom, quantity one."}
            with patch.object(extractor, "_responses", new=AsyncMock(return_value=deepcopy(response_body))) as responses, \
                 TestClient(app_for(db, actor, extractor=extractor)) as client:
                with self.subTest(response=response_body["status"]):
                    created = client.post("/api/ai/draft-jobs", json=request)
                    self.assertEqual(created.status_code, 502)
                    job = db["ai_draft_jobs"].rows[0]
                    self.assertEqual(job["status"], "extraction_failed")
                    self.assertIsNone(job["draft_result"])
                    current = client.get(f"/api/ai/draft-jobs/{job['id']}").json()["job"]
                    saved = client.post(f"/api/ai/draft-jobs/{job['id']}/official-save", json={
                        "idempotency_key": "synthetic-save-check", "expected_output_version": current["output_version"],
                        "lane": "inventory_supply", "items": [{"name": "Synthetic broom", "category": "tools", "quantity": 1, "review_status": "reviewed"}],
                    })
                    self.assertEqual(saved.status_code, 409)
                    replay = client.post("/api/ai/draft-jobs", json=request)
                    self.assertEqual(replay.status_code, 201)
                    self.assertTrue(replay.json()["create_replayed"])
                    self.assertEqual(replay.json()["job"]["status"], "extraction_failed")
                    self.assertIsNone(replay.json()["job"]["draft_result"])
                    self.assertEqual(responses.await_count, 1)
                    self.assertFalse(db.get("inventory") and db["inventory"].rows)
                    self.assertFalse(db.get("ai_work_repair_tickets") and db["ai_work_repair_tickets"].rows)
                    self.assertEqual(db["ai_usage_daily"].rows[0]["draft_jobs_created"], 1)


if __name__ == "__main__":
    unittest.main()
