"""Actual saved provider output is source evidence, not current inventory authority.

ASGI route and atomic fake store are real test paths; only extraction, storage,
auth actor and the store are substitutes. No external provider or browser proof.
"""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_ai_draft_pipeline import FakeDb, app_for

FIXTURES = json.loads((Path(__file__).resolve().parents[2] / "frontend/src/testFixtures/aiUploadObservations.json").read_text())
ACTOR = {"id": "reviewer-1", "barn_id": "barn-1", "role": "barn_manager"}


@pytest.mark.parametrize("kind,reviewed_quantity", [("photo", None), ("pdf", 0)])
def test_reviewed_stock_is_not_repopulated_from_observed_or_purchased_quantity(kind, reviewed_quantity):
    fixture = deepcopy(FIXTURES[kind])

    class Extractor:
        async def extract(self, **_kwargs):
            return deepcopy(fixture["draft_result"])

    db = FakeDb()
    with TestClient(app_for(db, ACTOR, extractor=Extractor())) as client:
        response = client.post("/api/ai/draft-jobs", json={"source_type": fixture["source_type"], "source_text": "Synthetic retained output fixture"})
        assert response.status_code == 201, response.text
        job = response.json()["job"]
        candidates = job["draft_result"]["draft_inventory_candidates"]
        selected = candidates[1] if kind == "photo" else candidates[0]
        assert selected["quantity"] == (2 if kind == "photo" else 1)
        body = {
            "expected_output_version": job["output_version"], "idempotency_key": "reviewed-current-stock-1", "lane": "inventory_supply",
            "items": [{"name": selected["item_name"], "quantity": reviewed_quantity, "unit": selected.get("unit"), "storage_location": None, "review_status": "corrected",
                       "current_quantity_verified": reviewed_quantity is not None}],   # FF-05-R007
        }
        saved = client.post(f"/api/ai/draft-jobs/{job['id']}/official-save", json=body)
        assert saved.status_code == 200, saved.text
        replay = client.post(f"/api/ai/draft-jobs/{job['id']}/official-save", json=body)
        assert replay.json() == saved.json()
        refreshed = client.get(f"/api/ai/draft-jobs/{job['id']}").json()["job"]
        assert refreshed["draft_result"] == job["draft_result"]
        readback = client.get("/api/ai/draft-jobs/official-records", params={"lane": "inventory_supply"})
        assert readback.status_code == 200, readback.text
        assert readback.json()["records"][0]["quantity"] == reviewed_quantity
        assert readback.json()["records"][0]["storage_location"] is None
    assert len(db["inventory"].rows) == 1
    assert db["inventory"].rows[0]["quantity"] == reviewed_quantity
    assert db["inventory"].rows[0]["storage_location"] is None
