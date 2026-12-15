"""FF-05-R007 (acceptance FF-05-AC007): "Receipt bought 6 bags in June; owner says 2 remain; screenshot displays $40
paid. Review and confirm inventory rows. Purchase 6 retained historically; current 2 only after explicit review;
financial screenshot remains unverified observation through financial workflow."

The browser already leaves a purchased or photographed quantity out of stock on hand and asks the reviewer to confirm
any current quantity they enter (lib/aiInventoryReview.js). This pins the same limit on the server's official save, so
it holds whatever sends the request. ASGI route and the test pipeline's fake store; extraction is a fixture, no AI.
The payment half is test_financial_import_observations.py ("$40 paid" stays an unverified observation).
"""
from copy import deepcopy
import json
from pathlib import Path

from fastapi.testclient import TestClient
from test_ai_draft_pipeline import FakeDb, app_for

FIXTURES = json.loads((Path(__file__).resolve().parents[2] / "frontend/src/testFixtures/aiUploadObservations.json").read_text())
ACTOR = {"id": "reviewer-1", "barn_id": "barn-1", "role": "barn_manager"}


def _receipt_for_six_bags():
    draft = deepcopy(FIXTURES["pdf"]["draft_result"])
    draft["order_date"] = "2026-06-14"
    draft["draft_inventory_candidates"] = [{**draft["draft_inventory_candidates"][0], "item_name": "Pine shavings",
                                            "quantity": 6, "unit": "bags"}]
    return draft


def _job(client, source_type="invoice"):
    response = client.post("/api/ai/draft-jobs", json={"source_type": source_type, "source_text": "Synthetic receipt"})
    assert response.status_code == 201, response.text
    return response.json()["job"]


def _save(client, job, item, key):
    body = {"expected_output_version": job["output_version"], "idempotency_key": key, "lane": "inventory_supply",
            "items": [{"name": "Pine shavings", "unit": "bags", "review_status": "corrected", **item}]}
    return client.post(f"/api/ai/draft-jobs/{job['id']}/official-save", json=body)


def _client(db, draft):
    class Extractor:
        async def extract(self, **_kwargs):
            return deepcopy(draft)
    return TestClient(app_for(db, ACTOR, extractor=Extractor()))


def test_a_purchased_quantity_is_refused_as_stock_unless_the_reviewer_says_they_counted_it():
    db, draft = FakeDb(), _receipt_for_six_bags()
    with _client(db, draft) as client:
        job = _job(client)
        assert job["draft_result"]["draft_inventory_candidates"][0]["quantity"] == 6
        refused = _save(client, job, {"quantity": 6}, "receipt-six-unverified")
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"]["code"] == "current_quantity_unverified"
    assert len(db["inventory"].rows) == 0


def test_the_counted_quantity_is_stock_and_the_purchase_stays_with_its_source():
    db, draft = FakeDb(), _receipt_for_six_bags()
    with _client(db, draft) as client:
        job = _job(client)
        saved = _save(client, job, {"quantity": 2, "current_quantity_verified": True}, "receipt-two-counted")
        assert saved.status_code == 200, saved.text
        refreshed = client.get(f"/api/ai/draft-jobs/{job['id']}").json()["job"]
        # The purchase of 6 is kept, as the source said it, apart from the stock.
        assert refreshed["draft_result"]["draft_inventory_candidates"][0]["quantity"] == 6
        assert refreshed["draft_result"]["order_date"] == "2026-06-14"
    row = db["inventory"].rows[0]
    assert row["quantity"] == 2 and row["quantity_basis"] == "entered_in_review"
    assert row["source_type"] == "invoice" and row["source_draft_job_id"] == job["id"]


def test_left_blank_the_stock_is_unknown_and_says_so():
    db, draft = FakeDb(), _receipt_for_six_bags()
    with _client(db, draft) as client:
        job = _job(client)
        saved = _save(client, job, {"quantity": None}, "receipt-unknown")
        assert saved.status_code == 200, saved.text
    row = db["inventory"].rows[0]
    assert row["quantity"] is None and row["quantity_basis"] == "unknown"


def test_a_photo_count_is_not_stock_either_and_zero_counts_as_a_quantity():
    db = FakeDb()
    draft = deepcopy(FIXTURES["photo"]["draft_result"])
    name = draft["draft_inventory_candidates"][1]["item_name"]
    with _client(db, draft) as client:
        job = _job(client, source_type="photo_inventory")
        body = {"expected_output_version": job["output_version"], "idempotency_key": "photo-zero", "lane": "inventory_supply",
                "items": [{"name": name, "quantity": 0, "review_status": "corrected"}]}
        refused = client.post(f"/api/ai/draft-jobs/{job['id']}/official-save", json=body)
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "current_quantity_unverified"
    assert len(db["inventory"].rows) == 0


def test_a_spoken_count_is_not_an_observed_source_and_keeps_todays_save():
    db = FakeDb()
    draft = {"draft_only": True, "review_required": True, "draft_inventory_candidates": [
        {"item_name": "Pine shavings", "quantity": 3, "unit": "bags", "review_status": "needs_review"}]}
    with _client(db, draft) as client:
        job = _job(client, source_type="voice_transcript")
        saved = _save(client, job, {"quantity": 3}, "voice-three")
        assert saved.status_code == 200, saved.text
    assert db["inventory"].rows[0]["quantity"] == 3



def test_a_save_made_before_the_mark_existed_still_replays_from_its_receipt():
    """A receipt kept before FF-05-R007 hashed requests that had no mark. The same request sent again now reads the
    mark as unticked, and still matches that receipt instead of reading as a different one."""
    import json as _json
    from routes.ai_assistant import AI_JOB_COLLECTION, OfficialSaveIn, _hash_text
    db, draft = FakeDb(), _receipt_for_six_bags()
    with _client(db, draft) as client:
        job = _job(client)
        first = _save(client, job, {"quantity": None}, "receipt-replay")
        assert first.status_code == 200, first.text
        body = {"expected_output_version": job["output_version"], "idempotency_key": "receipt-replay", "lane": "inventory_supply",
                "items": [{"name": "Pine shavings", "unit": "bags", "review_status": "corrected", "quantity": None}]}
        before = OfficialSaveIn(**body).model_dump(exclude={"idempotency_key"})
        for item in before["items"]:
            item.pop("current_quantity_verified")   # as the request read before the mark existed
        old_hash = _hash_text(_json.dumps(before, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
        stored = db[AI_JOB_COLLECTION].rows[0]
        stored["save_receipt"]["request_sha256"] = old_hash   # a receipt written by the earlier server
        again = _save(client, job, {"quantity": None}, "receipt-replay")
        assert again.status_code == 200, again.text
    assert len(db["inventory"].rows) == 1


def test_a_purchased_quantity_saved_before_the_mark_existed_replays_and_is_not_refused():
    """A receipt kept before FF-05-R007 may have saved a purchased quantity with no mark. The same request sent again
    is that save: it is read from its receipt before any refusal, so it is answered as saved, never refused."""
    import json as _json
    from routes.ai_assistant import AI_JOB_COLLECTION, OfficialSaveIn, _hash_text
    db, draft = FakeDb(), _receipt_for_six_bags()
    with _client(db, draft) as client:
        job = _job(client)
        # Stands in for the earlier server's save of 6 bags: saved here as counted, then its receipt is given the hash
        # the earlier server kept for the same request with no mark.
        first = _save(client, job, {"quantity": 6, "current_quantity_verified": True}, "receipt-six-replay")
        assert first.status_code == 200, first.text
        body = {"expected_output_version": job["output_version"], "idempotency_key": "receipt-six-replay", "lane": "inventory_supply",
                "items": [{"name": "Pine shavings", "unit": "bags", "review_status": "corrected", "quantity": 6}]}
        before = OfficialSaveIn(**body).model_dump(exclude={"idempotency_key"})
        for item in before["items"]:
            item.pop("current_quantity_verified")   # as the request read before the mark existed
        stored = db[AI_JOB_COLLECTION].rows[0]
        stored["save_receipt"]["request_sha256"] = _hash_text(
            _json.dumps(before, sort_keys=True, separators=(",", ":"), ensure_ascii=False))   # it saved 6, unmarked
        again = _save(client, job, {"quantity": 6}, "receipt-six-replay")
        assert again.status_code == 200, again.text
        unhashed = lambda r: {k: v for k, v in r.json()["save_receipt"].items() if k != "request_sha256"}
        assert unhashed(again) == unhashed(first) and again.json()["saved_records"] == first.json()["saved_records"]
    assert len(db["inventory"].rows) == 1


def test_the_refusal_names_the_row_when_two_rows_share_a_name():
    """Two rows may be the same item in two places. The refusal says which row needs the tick, not only the name."""
    db, draft = FakeDb(), _receipt_for_six_bags()
    with _client(db, draft) as client:
        job = _job(client)
        body = {"expected_output_version": job["output_version"], "idempotency_key": "two-shavings", "lane": "inventory_supply",
                "items": [{"name": "Pine shavings", "unit": "bags", "review_status": "corrected", "quantity": 2,
                           "storage_location": "Feed room", "current_quantity_verified": True},
                          {"name": "Pine shavings", "unit": "bags", "review_status": "corrected", "quantity": 4,
                           "storage_location": "Hay loft"}]}
        refused = client.post(f"/api/ai/draft-jobs/{job['id']}/official-save", json=body)
        assert refused.status_code == 422, refused.text
        detail = refused.json()["detail"]
        assert detail["code"] == "current_quantity_unverified" and detail["index"] == 1
        # The browser leaves rejected cards out of the request, so where the row's place is the request's, its storage
        # place says which of the two it is.
        assert detail["message"].startswith("Item 2 (Pine shavings, Hay loft): tick “I verified this current quantity”")
    assert len(db["inventory"].rows) == 0
